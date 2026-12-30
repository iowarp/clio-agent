from clio_agent.sdk import tool


@tool(read_only=True)
def read_notes(text: str) -> str:
    "Reads notes."
    return text
