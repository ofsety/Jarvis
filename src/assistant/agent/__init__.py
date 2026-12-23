"""Agent subsystem: conversation loop, tool orchestration, context management.

The Agent Core is the central orchestration layer that:
- Receives user messages
- Maintains conversation state
- Selects appropriate LLM via the router
- Manages tool execution loops
- Produces final responses
"""

from assistant.agent.conversation import Conversation, ConversationTurn
from assistant.agent.core import AgentCore, AgentConfig, AgentResult

__all__ = [
    "Conversation",
    "ConversationTurn",
    "AgentCore",
    "AgentConfig",
    "AgentResult",
]