#!/usr/bin/env python3
"""
Tests for progress_state module.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from progress_state import create_progress_state


class TestProgressState(unittest.TestCase):
    """Tests for ProgressState dataclass."""

    def test_default_initialization(self):
        """ProgressState should initialize with defaults."""
        state = create_progress_state()
        self.assertEqual(state.messages, [])
        self.assertFalse(state.complete)
        self.assertIsNone(state.error)
        self.assertIsNone(state.prepared_payload)
        self.assertIsNone(state.prepared_boundary)

    def test_add_message(self):
        """add_message should append to messages list."""
        state = create_progress_state()
        state.add_message("Test message 1")
        state.add_message("Test message 2")
        self.assertEqual(len(state.messages), 2)
        self.assertEqual(state.messages[0], "Test message 1")
        self.assertEqual(state.messages[1], "Test message 2")

    def test_reset(self):
        """reset should clear all state."""
        state = create_progress_state()
        state.add_message("Test")
        state.complete = True
        state.error = "Some error"
        state.prepared_payload = {"test": "data"}
        state.prepared_boundary = {"boundary": "data"}

        state.reset()

        self.assertEqual(state.messages, [])
        self.assertFalse(state.complete)
        self.assertIsNone(state.error)
        self.assertIsNone(state.prepared_payload)
        self.assertIsNone(state.prepared_boundary)

    def test_to_dict(self):
        """to_dict should return dictionary with key fields."""
        state = create_progress_state()
        state.add_message("Progress 1")
        state.add_message("Progress 2")
        state.complete = True
        state.error = None

        result = state.to_dict()

        self.assertIsInstance(result, dict)
        self.assertIn("messages", result)
        self.assertIn("complete", result)
        self.assertIn("error", result)
        self.assertEqual(result["messages"], ["Progress 1", "Progress 2"])
        self.assertTrue(result["complete"])
        self.assertIsNone(result["error"])

    def test_to_dict_copies_messages(self):
        """to_dict should return a copy of messages."""
        state = create_progress_state()
        state.add_message("Original")

        result = state.to_dict()
        result["messages"].append("Modified")

        # Original should be unchanged
        self.assertEqual(len(state.messages), 1)

    def test_to_dict_with_error(self):
        """to_dict should include error when set."""
        state = create_progress_state()
        state.error = "Something went wrong"

        result = state.to_dict()

        self.assertEqual(result["error"], "Something went wrong")


class TestCreateProgressState(unittest.TestCase):
    """Tests for create_progress_state factory function."""

    def test_creates_new_instance(self):
        """create_progress_state should create a new instance."""
        state1 = create_progress_state()
        state2 = create_progress_state()
        self.assertIsNot(state1, state2)

    def test_independent_instances(self):
        """Instances should be independent."""
        state1 = create_progress_state()
        state2 = create_progress_state()

        state1.add_message("Message for state1")

        self.assertEqual(len(state1.messages), 1)
        self.assertEqual(len(state2.messages), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
