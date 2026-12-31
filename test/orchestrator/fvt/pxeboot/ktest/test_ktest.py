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

"""Kernel validation suite (Ktest / kselftest) integration tests.

Executes first in the Build Stream validation workflow (order 40101+)
across all bare-metal nodes independent of functional groups.
"""

import pytest

from fvt.result import verify_pxeboot
from library.functions import (
    TestLogger,
    check_ktest_dmesg_cleanliness,
    check_ktest_kernel_subsystems_health,
    check_ktest_suite_execution,
)
from library.vars import TEST_CASES as TC


@pytest.mark.buildstream
@pytest.mark.sanity
@pytest.mark.ktest
@pytest.mark.order(40101)
def test_ktest_suite_execution(host):
    """Verify kernel validation suite (kselftest) executes and passes on all nodes."""
    tc = TC["ktest_suite_execution"]
    test_log = TestLogger(tc["title"], tc["id"])
    verify_pxeboot(test_log, tc, host, check_ktest_suite_execution)


@pytest.mark.buildstream
@pytest.mark.sanity
@pytest.mark.ktest
@pytest.mark.order(40102)
def test_ktest_kernel_subsystems_health(host):
    """Verify kernel health and untainted status across all nodes."""
    tc = TC["ktest_kernel_subsystems_health"]
    test_log = TestLogger(tc["title"], tc["id"])
    verify_pxeboot(test_log, tc, host, check_ktest_kernel_subsystems_health)


@pytest.mark.buildstream
@pytest.mark.sanity
@pytest.mark.ktest
@pytest.mark.order(40103)
def test_ktest_dmesg_cleanliness(host):
    """Verify kernel ring buffer contains no panics, oops, or critical errors."""
    tc = TC["ktest_dmesg_cleanliness"]
    test_log = TestLogger(tc["title"], tc["id"])
    verify_pxeboot(test_log, tc, host, check_ktest_dmesg_cleanliness)
