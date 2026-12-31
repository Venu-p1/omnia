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

"""Kernel validation suite (Ktest / kselftest) post-boot verification.

Executes on all bare-metal nodes across the inventory independent of
functional groups, validating kernel integrity, subsystem health, and
clean ring buffer diagnostics as Stage 1 of the Build Stream validation workflow.
"""

from typing import Any, Dict

from ..vars.pxeboot_vars import PXEBOOT_COMMANDS
from ._pxeboot_helpers import (
    load_runtime_context,
    remote_command,
    runtime_exception,
    runtime_result,
)
from ._workload_helpers import optional_skip as _skip


def _all_nodes(context: dict[str, Any]) -> list[dict[str, str]]:
    """Select mapping rows for all provisioned nodes independent of functional group."""
    return [
        row for row in context.get("rows", [])
        if row.get("ADMIN_IP") or row.get("HOSTNAME")
    ]


def check_ktest_suite_execution(host) -> Dict[str, Any]:
    """Execute kernel validation suite (kselftest) across all bare-metal nodes."""
    summary = "Kernel validation suite (kselftest) execution"
    try:
        context = load_runtime_context(host)
        rows = _all_nodes(context)
        if not rows:
            return _skip(summary, "No nodes mapped in runtime context")

        outcomes = {}
        for row in rows:
            key = row.get("HOSTNAME", row.get("ADMIN_IP", "unknown"))
            cmd = remote_command(
                host, row,
                PXEBOOT_COMMANDS["ktest_run_suite"],
            )
            if cmd.rc != 0:
                err_msg = cmd.stderr.strip() or cmd.stdout.strip()[:100]
                outcomes[key] = (
                    False,
                    f"Kernel validation failed (rc={cmd.rc}): {err_msg}",
                )
            else:
                outcomes[key] = (True, "Kernel self-tests passed (TAP PASS)")

        failed = [k for k, v in outcomes.items() if not v[0]]
        failed_details = [f"{k}: {v[1]}" for k, v in outcomes.items() if not v[0]]
        fields = [("Nodes evaluated", len(rows))]
        for key, (ok, detail) in outcomes.items():
            fields.append((f"  {key}", f"{'✓' if ok else '✗'} {detail}"))

        return runtime_result(
            not failed,
            summary,
            fields,
            "Kernel validation suite failures on: " + "; ".join(failed_details) if failed else "",
        )
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return runtime_exception(summary, exc)


def check_ktest_kernel_subsystems_health(host) -> Dict[str, Any]:  # pylint: disable=too-many-locals
    """Verify kernel health and untainted status across all nodes."""
    summary = "Kernel health and taint status"
    try:
        context = load_runtime_context(host)
        rows = _all_nodes(context)
        if not rows:
            return _skip(summary, "No nodes mapped in runtime context")

        outcomes = {}
        for row in rows:
            key = row.get("HOSTNAME", row.get("ADMIN_IP", "unknown"))
            cmd = remote_command(
                host, row,
                PXEBOOT_COMMANDS["ktest_kernel_taint"],
            )
            if cmd.rc != 0:
                outcomes[key] = (False, f"Failed to query kernel taint (rc={cmd.rc})")
                continue

            taint_val = cmd.stdout.strip()
            # Fatal taint mask: bit 0=proprietary, bit 1=forced module, bit 2=unsafe SMP,
            # bit 3=forced unload, bit 5=bad page, bit 7=kernel die/oops.
            fatal_taint_mask = (
                (1 << 0) | (1 << 1) | (1 << 2) | (1 << 3) | (1 << 5) | (1 << 7)
            )
            try:
                taint_int = int(taint_val)
                if (taint_int & fatal_taint_mask) != 0:
                    outcomes[key] = (False, f"Fatal kernel taint detected (value={taint_int})")
                else:
                    outcomes[key] = (True, f"Kernel clean (taint={taint_int})")
            except ValueError:
                outcomes[key] = (False, f"Invalid taint value: '{taint_val}'")

        failed = [k for k, v in outcomes.items() if not v[0]]
        failed_details = [f"{k}: {v[1]}" for k, v in outcomes.items() if not v[0]]
        fields = [("Nodes evaluated", len(rows))]
        for key, (ok, detail) in outcomes.items():
            fields.append((f"  {key}", f"{'✓' if ok else '✗'} {detail}"))

        return runtime_result(
            not failed,
            summary,
            fields,
            "Kernel taint anomalies on: " + "; ".join(failed_details) if failed else "",
        )
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return runtime_exception(summary, exc)


def check_ktest_dmesg_cleanliness(host) -> Dict[str, Any]:
    """Verify kernel ring buffer contains no panics, oops, or call traces."""
    summary = "Kernel dmesg log cleanliness"
    try:
        context = load_runtime_context(host)
        rows = _all_nodes(context)
        if not rows:
            return _skip(summary, "No nodes mapped in runtime context")

        outcomes = {}
        for row in rows:
            key = row.get("HOSTNAME", row.get("ADMIN_IP", "unknown"))
            cmd = remote_command(
                host, row,
                PXEBOOT_COMMANDS["ktest_dmesg_errors"],
            )
            if cmd.rc > 1:
                outcomes[key] = (False, f"SSH or command execution failure (rc={cmd.rc})")
            elif cmd.rc == 0 and cmd.stdout.strip():
                first_err = cmd.stdout.strip().splitlines()[0][:80]
                outcomes[key] = (False, f"Critical kernel error in dmesg: {first_err}")
            else:
                outcomes[key] = (True, "No kernel panics, oops, or critical errors in dmesg")

        failed = [k for k, v in outcomes.items() if not v[0]]
        failed_details = [f"{k}: {v[1]}" for k, v in outcomes.items() if not v[0]]
        fields = [("Nodes evaluated", len(rows))]
        for key, (ok, detail) in outcomes.items():
            fields.append((f"  {key}", f"{'✓' if ok else '✗'} {detail}"))

        return runtime_result(
            not failed,
            summary,
            fields,
            "Kernel dmesg errors on: " + "; ".join(failed_details) if failed else "",
        )
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return runtime_exception(summary, exc)
