#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Philipp Schein
"""Start C200 Controls. Works from the repository, or through a symlink to this file."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from c200ui.main import main  # noqa: E402

main()
