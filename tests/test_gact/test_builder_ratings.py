"""A session record carries the person's ratings of its answers."""

from __future__ import annotations

from types import SimpleNamespace

from clio_agent.gact.builder.ratings import current_ratings


def _row(message: str, rating: str | None, comment: str = "", at: str = "1") -> SimpleNamespace:
    return SimpleNamespace(
        message_id=message,
        rating=rating,
        comment=comment,
        prompt_text="how much  porosity?",
        response_text="x" * 700,
        message_created_at=at,
    )


def test_the_latest_change_of_each_answer_is_kept_in_message_order() -> None:
    history = [
        _row("m2", "good", at="2"),
        _row("m1", "good", at="1"),
        _row("m1", "bad", "it never looked at the images", at="1"),
    ]
    rows = current_ratings(history)
    assert [(row["message_id"], row["rating"]) for row in rows] == [("m1", "bad"), ("m2", "good")]
    assert rows[0]["comment"] == "it never looked at the images"
    assert rows[0]["prompt"] == "how much porosity?" and len(rows[0]["answer"]) == 600


def test_a_withdrawn_thumb_without_a_comment_is_not_a_rating() -> None:
    assert current_ratings([_row("m1", "good"), _row("m1", None)]) == []
    kept = current_ratings([_row("m1", "bad", "wrong"), _row("m1", None, "wrong")])
    assert kept[0]["rating"] == "" and kept[0]["comment"] == "wrong"
