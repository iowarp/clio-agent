from clio import tool


@tool(read_only=True)
def read_words(text: str) -> str:
    "Reads."
    return text
