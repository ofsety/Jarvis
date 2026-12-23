"""Unit tests for conversation state management."""
from __future__ import annotations


from assistant.agent.conversation import Conversation, ConversationTurn


class TestConversation:
    """Tests for Conversation class."""

    def test_add_user_message(self) -> None:
        conv = Conversation()
        msg = conv.add_user_message("Hello")
        assert msg.role == "user"
        assert msg.content == "Hello"
        assert conv.message_count == 1

    def test_add_assistant_message(self) -> None:
        conv = Conversation()
        msg = conv.add_assistant_message("Hi there!")
        assert msg.role == "assistant"
        assert msg.content == "Hi there!"

    def test_add_tool_result(self) -> None:
        conv = Conversation()
        msg = conv.add_tool_result("call_1", "get_time", "2024-01-01T00:00:00")
        assert msg.role == "tool"
        assert msg.tool_call_id == "call_1"
        assert msg.name == "get_time"
        assert msg.content == "2024-01-01T00:00:00"

    def test_add_system_message(self) -> None:
        conv = Conversation()
        msg = conv.add_system_message("You are helpful")
        assert msg.role == "system"
        assert msg.content == "You are helpful"

    def test_get_messages(self) -> None:
        conv = Conversation()
        conv.add_user_message("Hello")
        conv.add_assistant_message("Hi")
        messages = conv.get_messages()
        assert len(messages) == 2
        assert messages[0].role == "user"
        assert messages[1].role == "assistant"

    def test_get_context_limit(self) -> None:
        conv = Conversation()
        for i in range(10):
            conv.add_user_message(f"Message {i}")
        context = conv.get_context(max_messages=3)
        assert len(context) == 3

    def test_clear(self) -> None:
        conv = Conversation()
        conv.add_user_message("Hello")
        conv.add_assistant_message("Hi")
        conv.clear()
        assert conv.message_count == 0

    def test_record_turn(self) -> None:
        conv = Conversation()
        turn = ConversationTurn(
            user_message="Hello",
            assistant_response="Hi!",
        )
        conv.record_turn(turn)
        assert conv.turn_count == 1

    def test_trim_history(self) -> None:
        conv = Conversation(max_history=5)
        for i in range(10):
            conv.add_user_message(f"Message {i}")
        # Should only keep last 5
        assert conv.message_count == 5

    def test_trim_keeps_system_messages(self) -> None:
        conv = Conversation(max_history=3)
        conv.add_system_message("System prompt")
        for i in range(5):
            conv.add_user_message(f"Message {i}")
        # System message should be kept
        messages = conv.get_messages()
        assert any(m.role == "system" for m in messages)

    def test_len(self) -> None:
        conv = Conversation()
        conv.add_user_message("Hello")
        assert len(conv) == 1


class TestConversationTurn:
    """Tests for ConversationTurn dataclass."""

    def test_creation(self) -> None:
        turn = ConversationTurn(
            user_message="Hello",
            assistant_response="Hi!",
        )
        assert turn.user_message == "Hello"
        assert turn.assistant_response == "Hi!"
        assert turn.tool_calls == []

    def test_to_dict(self) -> None:
        turn = ConversationTurn(
            user_message="Hello",
            assistant_response="Hi!",
        )
        d = turn.to_dict()
        assert d["user_message"] == "Hello"
        assert d["assistant_response"] == "Hi!"
        assert "timestamp" in d