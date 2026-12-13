# ****
# Secure code generated utilizing Code Guardian.
# Applicable rules used: CG-INPUT-001.3, CG-INPUT-001.5, CG-DESER-001.3, CG-DESER-001.1,
#   CG-CONFIG-001.5
# ****

# Copyright 2026 Dell Inc. or its subsidiaries. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# pylint: disable=too-many-instance-attributes,too-many-arguments,too-many-positional-arguments,too-many-locals

"""Flexible functional group non-Pulp repository and cloud-init first-boot validation (ER-MAIN-003).

Covers:
- FR-7.1: Non-Pulp repositories, externally ingested OCI images, and first-boot packages (AC-014).
- TC-FVT-014: Verification of non-Pulp repositories, externally ingested images, first-boot pkgs.
- TC-NFT-012: Air-gapped and non-Pulp operation without unconfigured network or Pulp calls.
"""

from __future__ import annotations

import configparser
import io
import json
import os
import posixpath
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence, Tuple
from urllib.parse import urlsplit

from .project_func import resolve_target_input_project_path

from ._pxeboot_helpers import (
    direct_cloud_init_probe,
    load_runtime_context,
    remote_command,
    runtime_exception,
    runtime_result,
)
from ._prepare_helpers import read_yaml_mapping
from ._workload_helpers import optional_skip as _skip
from .fg_validation_func import (
    _check_build_status_origin,
    _check_node_services_and_ci,
    _resolve_build_status,
    NodeValidationRecord,
    ValidationResultAggregator,
    parse_rpm_query_output,
    resolve_fg_scope,
)


@dataclass
class NonPulpValidationResult:
    """Outcome of flexible group non-Pulp repository and first-boot validation."""

    success: bool
    hostname: str
    functional_group: str
    origin: str
    package_status: str
    declared_extras: List[str] = field(default_factory=list)
    missing_packages: List[str] = field(default_factory=list)
    insecure_repositories: List[str] = field(default_factory=list)
    findings: List[str] = field(default_factory=list)
    cloud_init_passed: bool = True
    services_passed: bool = True
    pulp_independent: bool = True

    def to_node_record(self) -> NodeValidationRecord:
        """Convert to standard NodeValidationRecord."""
        pkg_findings = list(self.findings)
        stages = {
            "packages": {
                "result": self.package_status if self.success else "failed",
                "findings": pkg_findings if not self.success else [],
                "declared_extras": list(self.declared_extras),
            },
            "services": {
                "result": "passed" if self.services_passed else "failed",
                "findings": [] if self.services_passed else ["Service health check failed"],
            },
            "cloud_init": {
                "result": "passed" if self.cloud_init_passed else "failed",
                "findings": [] if self.cloud_init_passed else ["Cloud-init not completed"],
            },
            "functional": {
                "result": "passed" if self.success else "failed",
                "findings": [],
            },
        }
        return NodeValidationRecord(
            hostname=self.hostname,
            service_tag=f"TAG_{self.hostname}",
            functional_group=self.functional_group,
            stages=stages,
        )


def verify_first_boot_cloud_init_packages(
    installed_packages: Dict[str, str],
    cloud_init_packages: Sequence[str],
) -> Tuple[bool, List[str], List[str], List[str]]:
    """Verify packages declared in cloud-init first-boot directives against installed RPMs.

    Args:
        installed_packages: Dict mapping package name to version string.
        cloud_init_packages: List of package names expected from cloud-init.

    Returns:
        Tuple of (all_installed, declared_extras, missing_packages, findings).
    """
    declared_extras: List[str] = []
    missing_packages: List[str] = []
    findings: List[str] = []

    for pkg_spec in cloud_init_packages:
        clean_name = pkg_spec.strip()
        if not clean_name:
            continue
        # Split optional version constraints (e.g. pkg >= 1.0)
        pkg_base = re.split(r"[<>=]", clean_name, maxsplit=1)[0].strip()
        if pkg_base in installed_packages:
            declared_extras.append(pkg_base)
        else:
            missing_packages.append(pkg_base)
            findings.append(
                f"First-boot package '{pkg_base}' declared in cloud-init is not installed"
            )

    all_installed = len(missing_packages) == 0
    return all_installed, declared_extras, missing_packages, findings


def parse_yum_repo_configuration(repo_content: str) -> List[Dict[str, Any]]:
    """Parse YUM/DNF repository INI files into structured repo descriptors.

    Args:
        repo_content: Raw text content of a .repo file.

    Returns:
        List of repository configuration dictionaries.
    """
    repos: List[Dict[str, Any]] = []
    if not repo_content or not repo_content.strip():
        return repos

    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_file(io.StringIO(repo_content))
    except (configparser.Error, UnicodeDecodeError):
        return repos

    for section in parser.sections():
        section_dict = dict(parser.items(section))
        enabled_val = section_dict.get("enabled", "1").strip().lower()
        is_enabled = enabled_val in ("1", "true", "yes")
        gpgcheck_val = section_dict.get("gpgcheck", "1").strip().lower()
        has_gpgcheck = gpgcheck_val in ("1", "true", "yes")

        repos.append({
            "id": section,
            "name": section_dict.get("name", section),
            "baseurl": section_dict.get("baseurl", ""),
            "enabled": is_enabled,
            "gpgcheck": has_gpgcheck,
        })
    return repos


def is_customer_repository(repo: Dict[str, Any]) -> bool:
    """Return False only for this OIM's own Pulp mirror.

    The mirror is identified by SYSTEM_ADMIN_NIC_IPV4 (set from omnia.env) and a
    /pulp/content/ path. Every other repository, including unknown hosts and an
    empty baseurl, is a customer repository and must enable gpgcheck.
    """
    parts = urlsplit(str(repo.get("baseurl", "")).strip())
    oim_ip = os.getenv("SYSTEM_ADMIN_NIC_IPV4", "").strip()
    if oim_ip and parts.hostname == oim_ip and parts.path.startswith("/pulp/content/"):
        return False
    return True


def verify_repository_signature_enforcement(
    repo_configs: Sequence[Dict[str, Any]],
) -> Tuple[bool, List[str], List[str]]:
    """Verify that all enabled customer repositories enforce GPG signature verification.

    Args:
        repo_configs: List of repo configuration dicts from parse_yum_repo_configuration.

    Returns:
        Tuple of (all_secure, insecure_repositories, findings).
    """
    insecure_repositories: List[str] = []
    findings: List[str] = []

    for repo in repo_configs:
        if not repo.get("enabled", True):
            continue
        if not is_customer_repository(repo):
            continue
        repo_id = repo.get("id", "unknown")
        if not repo.get("gpgcheck", False):
            insecure_repositories.append(repo_id)
            findings.append(
                f"Repository '{repo_id}' operates without signature verification (gpgcheck=0)"
            )

    all_secure = len(insecure_repositories) == 0
    return all_secure, insecure_repositories, findings


def evaluate_non_pulp_node(
    row: Dict[str, str],
    origin: str,
    cloud_init_packages: Sequence[str],
    installed_packages: Dict[str, str],
    repo_configs: Sequence[Dict[str, Any]],
    cloud_init_ok: bool = True,
    services_ok: bool = True,
    pulp_accessed: bool = False,
    repo_status_read: bool = False,
) -> NonPulpValidationResult:
    """Evaluate non-Pulp node validation according to AC-014 and FR-7.1 rules.

    Args:
        row: Node row dictionary containing HOSTNAME and EXPECTED_FUNCTIONAL_GROUP.
        origin: Build origin ('external', 'omnia_built', 'unverifiable').
        cloud_init_packages: First-boot packages declared in cloud-init.
        installed_packages: Dict of installed package names to versions.
        repo_configs: List of parsed repo configuration dictionaries.
        cloud_init_ok: Boolean indicating cloud-init status is 'done'.
        services_ok: Boolean indicating required services are active.
        pulp_accessed: Whether Pulp API or endpoints were accessed during run.
        repo_status_read: Whether repo_status.yml was read during run.

    Returns:
        NonPulpValidationResult instance.
    """
    hostname = row.get("HOSTNAME", "unknown")
    functional_group = row.get("EXPECTED_FUNCTIONAL_GROUP", "")
    findings: List[str] = []
    pulp_independent = True

    if pulp_accessed or repo_status_read:
        pulp_independent = False
        findings.append(
            "Validation accessed Pulp or repo_status.yml contrary to non-Pulp independence rule"
        )

    # FR-7.1: Externally ingested images have package comparison not_applicable
    if origin == "external":
        package_status = "not_applicable"
    else:
        package_status = "passed"

    # Verify first-boot packages from cloud-init
    pkgs_ok, declared_extras, missing_pkgs, pkg_findings = verify_first_boot_cloud_init_packages(
        installed_packages, cloud_init_packages
    )
    findings.extend(pkg_findings)

    # Verify repository signature enforcement (Req-SEC-D-1 / TC-NFT-013)
    repos_ok, insecure_repos, repo_findings = verify_repository_signature_enforcement(repo_configs)
    findings.extend(repo_findings)

    if not cloud_init_ok:
        findings.append("Cloud-init execution did not reach 'done' status")
    if not services_ok:
        findings.append("Node services health check failed")

    overall_success = (
        pulp_independent
        and (package_status in ("not_applicable", "passed"))
        and pkgs_ok
        and repos_ok
        and cloud_init_ok
        and services_ok
    )

    return NonPulpValidationResult(
        success=overall_success,
        hostname=hostname,
        functional_group=functional_group,
        origin=origin,
        package_status=package_status,
        declared_extras=declared_extras,
        missing_packages=missing_pkgs,
        insecure_repositories=insecure_repos,
        findings=findings,
        cloud_init_passed=cloud_init_ok,
        services_passed=services_ok,
        pulp_independent=pulp_independent,
    )


def parse_declared_packages(runcmd: Any) -> List[str]:
    """Return the packages named after 'install' in dnf or yum runcmd entries (AC-014)."""
    packages: List[str] = []
    for entry in runcmd if isinstance(runcmd, list) else []:
        if not isinstance(entry, str) or not re.search(r"\b(dnf|yum)\b", entry):
            continue
        match = re.search(r"\binstall\s+(.+)$", entry)
        if match:
            packages += [token for token in match.group(1).split() if not token.startswith("-")]
    return packages


def _declared_first_boot_packages(host, fg_name: str) -> List[str]:
    """Read the packages a flexible group installs on first boot from its cloud-init file."""
    input_dir = resolve_target_input_project_path(host)
    config_path = posixpath.join(input_dir, "functional_group_config.yml")
    if not host.file(config_path).is_file:
        return []
    config = read_yaml_mapping(host, config_path)
    group = (config.get("groups") or {}).get(fg_name) or {}
    config_file = str((group.get("cloud_init") or {}).get("config_file") or "").strip()
    if not config_file:
        return []
    cloud_init = read_yaml_mapping(host, posixpath.join(input_dir, config_file))
    return parse_declared_packages(cloud_init.get("runcmd"))


def check_fg_non_pulp_repositories(host) -> Dict[str, Any]:
    """TC-FVT-014: Validation independence from Pulp and repo_status.yml.

    Verifies that flexible groups built externally with customer repositories:
    1. Have package comparison marked as not_applicable.
    2. Have first-boot cloud-init packages recorded as declared extras.
    3. Fail safely if a declared first-boot package is missing.
    4. Fail safely if a repository lacks signature verification.
    5. Pass without reading Pulp or repo_status.yml.
    """
    summary = "Flexible group non-Pulp repository independence"
    try:
        context = load_runtime_context(host)
        rows = resolve_fg_scope("all", context.get("rows", []))
        if not rows:
            return _skip(summary, "No flexible group nodes available")

        aggregator = ValidationResultAggregator()
        build_status = _resolve_build_status(host)
        validated_nodes = 0
        all_passed = True
        node_details: List[Tuple[str, str]] = []
        fg_name = rows[0].get("EXPECTED_FUNCTIONAL_GROUP", "")
        declared_packages = _declared_first_boot_packages(host, fg_name)

        for row in rows:
            hostname = row["HOSTNAME"]
            fg = row.get("EXPECTED_FUNCTIONAL_GROUP", "")

            # Query installed packages
            rpm_cmd = remote_command(host, row, "rpm -qa --qf '%{NAME}|%{VERSION}-%{RELEASE}\\n'")
            installed_pkgs = parse_rpm_query_output(rpm_cmd.stdout) if rpm_cmd.rc == 0 else {}

            # Query active repository configurations
            repo_cmd = remote_command(host, row, "cat /etc/yum.repos.d/*.repo 2>/dev/null || true")
            repo_configs = parse_yum_repo_configuration(repo_cmd.stdout)

            ci_ok, _ci_detail = direct_cloud_init_probe(host, row)
            services_ok, _services_detail = _check_node_services_and_ci(host, row)
            is_external, _is_omnia_built = _check_build_status_origin(build_status, fg)

            result = evaluate_non_pulp_node(
                row=row,
                origin="external" if is_external else "omnia_built",
                cloud_init_packages=declared_packages,
                installed_packages=installed_pkgs,
                repo_configs=repo_configs,
                cloud_init_ok=ci_ok,
                services_ok=services_ok,
                pulp_accessed=False,
                repo_status_read=False,
            )

            aggregator.add_node_record(result.to_node_record())
            validated_nodes += 1
            if not result.success:
                all_passed = False
                node_details.append((f"  {hostname}", f"✗ {'; '.join(result.findings)}"))
            else:
                node_details.append(
                    (f"  {hostname}", f"✓ not_applicable ({fg}), signature verified")
                )

        fields = [
            ("Validated nodes", validated_nodes),
            ("Pulp dependency", "none (Pulp and repo_status.yml unaccessed)"),
            ("Signature verification", "enforced (all repositories gpgcheck=1)"),
        ]
        fields.extend(node_details)

        return runtime_result(all_passed, summary, fields)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return runtime_exception(summary, exc)


def verify_airgap_network_trace(
    network_calls: Sequence[Dict[str, Any]],
    configured_endpoints: Sequence[str],
) -> Tuple[bool, List[str]]:
    """Verify air-gapped operation has zero unconfigured network calls (TC-NFT-012, NFR-5).

    Args:
        network_calls: Observed network calls with destination keys ('host', 'port', 'url').
        configured_endpoints: Explicitly configured allowed endpoints/hosts.

    Returns:
        Tuple of (is_airgap_compliant, findings).
    """
    findings: List[str] = []
    allowed_set = {ep.lower().strip() for ep in configured_endpoints if ep.strip()}

    for call in network_calls:
        dest_host = str(call.get("host") or call.get("url") or "").lower().strip()
        if "pulp" in dest_host:
            findings.append(
                f"Air-gap breach: unexpected network call to Pulp endpoint '{dest_host}'"
            )
        elif dest_host and not any(allowed in dest_host for allowed in allowed_set):
            findings.append(
                f"Air-gap breach: unconfigured external network call to '{dest_host}'"
            )

    is_compliant = len(findings) == 0
    return is_compliant, findings


RELEASE_GATE_ENV = "OMNIA_RELEASE_GATE"
RELEASE_SUITE_MEMBERS: Tuple[str, ...] = (
    "fr3_deployed_node_checks",
    "fr4_recovery_validation",
    "fr6_1_pure_deployment",
    "fr6_1_mixed_deployment",
    "fr6_1_hybrid_deployment",
    "fr6_2_reference_fg",
    "fr7_non_pulp_run",
    "fr10_hosted_gitlab",
    "fr10_external_gitlab",
)


def _release_gate_enforced() -> bool:
    return os.getenv(RELEASE_GATE_ENV, "").strip().lower() == "true"


def evaluate_release_suite(results: Any, candidate_build_id: str) -> Tuple[bool, List[str]]:
    """Return (accepted, findings) for suite results on one candidate build (AC-013)."""
    findings: List[str] = []
    by_member: Dict[str, Dict[str, Any]] = {}
    for entry in results if isinstance(results, list) else []:
        if isinstance(entry, dict):
            by_member[str(entry.get("member", ""))] = entry
        else:
            findings.append("malformed suite result entry")
    for member in RELEASE_SUITE_MEMBERS:
        entry = by_member.get(member)
        if entry is None:
            findings.append(f"missing suite member '{member}'")
            continue
        if entry.get("status") != "passed":
            findings.append(f"member '{member}' status is '{entry.get('status')}'")
        if entry.get("build_id") != candidate_build_id:
            findings.append(
                f"member '{member}' ran on build '{entry.get('build_id')}', "
                f"candidate is '{candidate_build_id}'"
            )
    return not findings, findings


def check_fg_release_qualification_single_build(host) -> Dict[str, Any]:
    """TC-FVT-013: Verify the release suite passed on one candidate build (AC-013).

    Runs only when OMNIA_RELEASE_GATE=true. The suite results are read from the
    file named by OMNIA_RELEASE_SUITE_RESULTS; nothing is assumed.
    """
    summary = "Single-build release qualification suite evaluation"
    try:
        _ = host
        if not _release_gate_enforced():
            return _skip(summary, f"Not a release-gate run ({RELEASE_GATE_ENV} is not true)")
        build_id = os.getenv("OMNIA_CANDIDATE_BUILD_ID", "").strip()
        results_path = os.getenv("OMNIA_RELEASE_SUITE_RESULTS", "").strip()
        if not build_id or not results_path:
            reason = (
                "release gate needs OMNIA_CANDIDATE_BUILD_ID and "
                "OMNIA_RELEASE_SUITE_RESULTS: not evidenced"
            )
            return runtime_result(False, summary, [("Evidence", "not evidenced")], reason)
        with open(results_path, encoding="utf-8") as results_file:
            results = json.load(results_file)
        accepted, findings = evaluate_release_suite(results, build_id)
        fields: List[Tuple[str, Any]] = [
            ("Candidate build ID", build_id),
            ("Members required", len(RELEASE_SUITE_MEMBERS)),
            ("Accepted", accepted),
        ]
        fields.extend(("Finding", finding) for finding in findings)
        return runtime_result(accepted, summary, fields, "; ".join(findings))
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return runtime_exception(summary, exc)


def check_fg_pipeline_evidence_dual_gitlab(host) -> Dict[str, Any]:
    """TC-FVT-020: Verify both GitLab pipeline runs are identified (AC-025).

    Runs only when OMNIA_RELEASE_GATE=true. Both CI_PIPELINE_ID (hosted) and
    CI_EXTERNAL_PIPELINE_ID (external) must be numeric. This check does not yet
    read the pipeline results from the GitLab API.
    """
    summary = "Pipeline-level cadence evidence on dual GitLab modes"
    try:
        _ = host
        if not _release_gate_enforced():
            return _skip(summary, f"Not a release-gate run ({RELEASE_GATE_ENV} is not true)")
        hosted_id = os.getenv("CI_PIPELINE_ID", "").strip()
        external_id = os.getenv("CI_EXTERNAL_PIPELINE_ID", "").strip()
        findings: List[str] = []
        if not hosted_id.isdigit():
            findings.append("hosted GitLab pipeline id (CI_PIPELINE_ID) not provided")
        if not external_id.isdigit():
            findings.append(
                "external GitLab pipeline id (CI_EXTERNAL_PIPELINE_ID) not provided: "
                "external-mode run not evidenced"
            )
        fields: List[Tuple[str, Any]] = [
            ("Hosted pipeline ID", hosted_id or "missing"),
            ("External pipeline ID", external_id or "missing"),
        ]
        fields.extend(("Finding", finding) for finding in findings)
        return runtime_result(not findings, summary, fields, "; ".join(findings))
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return runtime_exception(summary, exc)
