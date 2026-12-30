from clio import tool


@tool(read_only=True)
def count_words(text: str) -> str:
    "Counts."
    return text
