"""Tests for linear-time Python test-import detection in command_test_guard."""
from __future__ import annotations

import unittest

from api_agent_gateway.command_test_guard import starts_test_runner


class ImportSearchLengthTests(unittest.TestCase):
    def test_long_repeated_import_and_many_blanks(self):
        repeated = f"python3 -c '{'import ' * 40_000}'"
        blanks = f"python3 -c 'import{' ' * 300_000}'"
        self.assertFalse(starts_test_runner(repeated))
        self.assertFalse(starts_test_runner(blanks))
        self.assertTrue(starts_test_runner(f"python3 -c '{'import ' * 40_000}unittest'"))
        self.assertTrue(starts_test_runner(f"python3 -c 'import{' ' * 300_000}pytest'"))

    def test_import_forms_found(self):
        refused = [
            "python3 -c 'import unittest'",
            "python3 -c 'import pytest'",
            "python3 -c 'import os, unittest, sys'",
            "python3 -c 'import os,pytest'",
            "python3 -c 'import os,\n    unittest'",
            "python3 -c 'import os,\npytest'",
            "python3 -c 'x=1;import unittest'",
            "python3 -c 'if True:import pytest'",
            "python3 -c '(import unittest)'",
            "python3 -c 'from unittest import TestCase'",
            "python3 -c 'from pytest import fixture'",
            "python3 -c 'from unittest.mock import patch'",
            "python3 -c \"__import__('unittest')\"",
            "python3 -c 'importlib.import_module(\"pytest\")'",
            "python3 -c \"import_module( 'unittest' )\"",
            "python3 <<< 'import unittest'",
        ]
        for command in refused:
            with self.subTest(command=command):
                self.assertTrue(starts_test_runner(command))

    def test_allowed_names_and_other_modules(self):
        allowed = [
            "python3 -c 'import my_unittest'",
            "python3 -c 'import unittest2'",
            "python3 -c 'import pytest_cov'",
            "python3 -c 'from my_pytest import helper'",
            "python3 -c \"__import__('unittest_helper')\"",
            "python3 -c 'importlib.import_module(\"pytest_mock\")'",
            "python3 -c 'import os, sys, json'",
            "python3 -c 'from pathlib import Path'",
            "python3 -c \"__import__('json')\"",
            "python3 -c 'import os; print(\"unittest\")'",
            "python3 -c 'reimport unittest'",
            "python3 <<< 'import os'",
        ]
        for command in allowed:
            with self.subTest(command=command):
                self.assertFalse(starts_test_runner(command))
