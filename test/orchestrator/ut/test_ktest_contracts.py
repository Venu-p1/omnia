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

"""Unit tests for Kernel validation suite (Ktest / kselftest) contracts.

Verifies:
- Catalog contract: ktest in baseos_group and packages definition.
- Pipeline order contract: ktest executes first in buildstream validation (order 40101).
- Multi-node contract: ktest targets all nodes independent of functional groups.
- Health check contracts: taint detection, dmesg error reporting, suite pass/fail handling.
"""

import json
import os
from unittest.mock import MagicMock, patch

from fvt.pxeboot.ktest.test_ktest import (
    test_ktest_dmesg_cleanliness as _ktest_dmesg_cleanliness,
    test_ktest_kernel_subsystems_health as _ktest_kernel_subsystems_health,
    test_ktest_suite_execution as _ktest_suite_execution,
)
from library.functions.ktest_pxeboot_func import (
    _all_nodes,
    check_ktest_dmesg_cleanliness,
    check_ktest_kernel_subsystems_health,
    check_ktest_suite_execution,
)


class TestKtestCatalogContract:
    """Verify ktest catalog entries and base OS group inclusion."""

    def test_catalog_rhel_contains_ktest_in_baseos(self):
        """Ensure ktest is defined in baseos_group for RHEL 10.0 and 10.2."""
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../"))
        cat_path = os.path.join(root, "src/main/samples/catalog_rhel.json")
        with open(cat_path, "r", encoding="utf-8") as f:
            data = json.load(f)["catalog"]

        baseos_10_0 = data["groups"]["baseos_group_10.0"]["components"]
        baseos_10_2 = data["groups"]["baseos_group_10.2"]["components"]
        assert "ktest" in baseos_10_0, "ktest missing from baseos_group_10.0"
        assert "ktest" in baseos_10_2, "ktest missing from baseos_group_10.2"

        packages = data["packages"]
        assert "ktest" in packages, "ktest missing from catalog packages"
        ktest_pkg = packages["ktest"]
        assert ktest_pkg["packagetype"] == "rpm"
        archs = {s["architecture"] for s in ktest_pkg["sources"]}
        assert "x86_64" in archs
        assert "aarch64" in archs

    def test_cadence_catalog_contains_ktest(self):
        """Ensure ktest is defined in cadence catalog baseos_group."""
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../"))
        cat_path = os.path.join(root, "src/main/samples/cadence_catalog_rhel.json")
        with open(cat_path, "r", encoding="utf-8") as f:
            data = json.load(f)["catalog"]

        baseos = data["groups"]["baseos_group"]["components"]
        assert "ktest" in baseos, "ktest missing from cadence baseos_group"
        assert "ktest" in data["packages"], "ktest missing from cadence packages"


class TestKtestExecutionOrderContract:
    """Verify Ktest is marked to execute first in Build Stream validation."""

    def test_ktest_order_is_first_in_validation(self):
        """Ktest must run immediately after pxeboot (order 40000) and before all services."""
        order_exec = _ktest_suite_execution.pytestmark
        order_num = [m.args[0] for m in order_exec if m.name == "order"][0]
        assert order_num == 40101, f"Expected order 40101, got {order_num}"

        # Verify it precedes minimal_os (40501) and slurm_jobs (41201)
        assert order_num < 40501
        assert order_num < 41201

    def test_ktest_markers_include_buildstream_and_sanity(self):
        """Ktest must carry buildstream, sanity, and ktest markers."""
        marker_names = {m.name for m in _ktest_suite_execution.pytestmark}
        assert "buildstream" in marker_names
        assert "sanity" in marker_names
        assert "ktest" in marker_names


class TestKtestNodeSelectionContract:  # pylint: disable=too-few-public-methods
    """Verify Ktest selects all nodes across functional groups."""

    def test_all_nodes_independent_of_functional_groups(self):
        """Selects controllers, compute, login, and storage nodes alike."""
        context = {
            "rows": [
                {
                    "HOSTNAME": "ctrl1",
                    "ADMIN_IP": "192.0.2.1",
                    "EXPECTED_FUNCTIONAL_GROUP": "slurm_control_node",
                },
                {
                    "HOSTNAME": "comp1",
                    "ADMIN_IP": "192.0.2.2",
                    "EXPECTED_FUNCTIONAL_GROUP": "slurm_compute_node",
                },
                {
                    "HOSTNAME": "login1",
                    "ADMIN_IP": "192.0.2.3",
                    "EXPECTED_FUNCTIONAL_GROUP": "login_node",
                },
                {
                    "HOSTNAME": "os1",
                    "ADMIN_IP": "192.0.2.4",
                    "EXPECTED_FUNCTIONAL_GROUP": "os_x86_64",
                },
            ]
        }
        nodes = _all_nodes(context)
        assert len(nodes) == 4
        hostnames = [n["HOSTNAME"] for n in nodes]
        assert "ctrl1" in hostnames
        assert "comp1" in hostnames
        assert "login1" in hostnames
        assert "os1" in hostnames


class TestKtestExecutionLogic:
    """Verify check_ktest_suite_execution handling of pass, fail, and skip outcomes."""

    @patch("library.functions.ktest_pxeboot_func.load_runtime_context")
    def test_ktest_skipped_when_no_nodes(self, mock_ctx):
        """Skip when no nodes are mapped in context."""
        mock_ctx.return_value = {"rows": []}
        res = check_ktest_suite_execution(MagicMock())
        assert res["skipped"] is True

    @patch("library.functions.ktest_pxeboot_func.remote_command")
    @patch("library.functions.ktest_pxeboot_func.load_runtime_context")
    def test_ktest_passes_when_all_nodes_pass(self, mock_ctx, mock_cmd):
        """Pass when all nodes report rc=0."""
        mock_ctx.return_value = {
            "rows": [
                {"HOSTNAME": "node1", "ADMIN_IP": "192.0.2.1"},
                {"HOSTNAME": "node2", "ADMIN_IP": "192.0.2.2"},
            ]
        }
        mock_cmd.return_value = MagicMock(
            rc=0, stdout="TAP version 13\nok 1 - ktest\n", stderr=""
        )
        res = check_ktest_suite_execution(MagicMock())
        assert res["success"] is True
        assert res["skipped"] is False

    @patch("library.functions.ktest_pxeboot_func.remote_command")
    @patch("library.functions.ktest_pxeboot_func.load_runtime_context")
    def test_ktest_fails_when_node_fails(self, mock_ctx, mock_cmd):
        """Fail and identify failing node when rc!=0."""
        mock_ctx.return_value = {
            "rows": [
                {"HOSTNAME": "node1", "ADMIN_IP": "192.0.2.1"},
                {"HOSTNAME": "node2", "ADMIN_IP": "192.0.2.2"},
            ]
        }

        def side_effect(_host, row, _cmd):
            if row["HOSTNAME"] == "node2":
                return MagicMock(rc=1, stdout="", stderr="selftest vm_malloc FAILED")
            return MagicMock(rc=0, stdout="ok", stderr="")

        mock_cmd.side_effect = side_effect
        res = check_ktest_suite_execution(MagicMock())
        assert res["success"] is False
        assert "node2" in res["error"]


class TestKtestHealthAndDmesg:
    """Verify kernel taint and dmesg error detection."""

    @patch("library.functions.ktest_pxeboot_func.remote_command")
    @patch("library.functions.ktest_pxeboot_func.load_runtime_context")
    def test_kernel_taint_clean(self, mock_ctx, mock_cmd):
        """Clean taint value 0 passes validation."""
        mock_ctx.return_value = {"rows": [{"HOSTNAME": "node1", "ADMIN_IP": "192.0.2.1"}]}
        mock_cmd.return_value = MagicMock(rc=0, stdout="0\n")
        res = check_ktest_kernel_subsystems_health(MagicMock())
        assert res["success"] is True

    @patch("library.functions.ktest_pxeboot_func.remote_command")
    @patch("library.functions.ktest_pxeboot_func.load_runtime_context")
    def test_kernel_fatal_taint_detected(self, mock_ctx, mock_cmd):
        """Fatal taint bit (bad page = 32) triggers failure."""
        mock_ctx.return_value = {"rows": [{"HOSTNAME": "node1", "ADMIN_IP": "192.0.2.1"}]}
        mock_cmd.return_value = MagicMock(rc=0, stdout="32\n")
        res = check_ktest_kernel_subsystems_health(MagicMock())
        assert res["success"] is False
        assert "Fatal kernel taint detected" in res["error"]

    @patch("library.functions.ktest_pxeboot_func.remote_command")
    @patch("library.functions.ktest_pxeboot_func.load_runtime_context")
    def test_dmesg_clean(self, mock_ctx, mock_cmd):
        """Clean dmesg output passes validation."""
        mock_ctx.return_value = {"rows": [{"HOSTNAME": "node1", "ADMIN_IP": "192.0.2.1"}]}
        mock_cmd.return_value = MagicMock(rc=0, stdout="")
        res = check_ktest_dmesg_cleanliness(MagicMock())
        assert res["success"] is True

    @patch("library.functions.ktest_pxeboot_func.remote_command")
    @patch("library.functions.ktest_pxeboot_func.load_runtime_context")
    def test_dmesg_critical_error_detected(self, mock_ctx, mock_cmd):
        """Critical error in dmesg triggers failure."""
        mock_ctx.return_value = {"rows": [{"HOSTNAME": "node1", "ADMIN_IP": "192.0.2.1"}]}
        mock_cmd.return_value = MagicMock(
            rc=0, stdout="kernel BUG at mm/page_alloc.c:123!\n"
        )
        res = check_ktest_dmesg_cleanliness(MagicMock())
        assert res["success"] is False
        assert "kernel BUG" in res["error"]
