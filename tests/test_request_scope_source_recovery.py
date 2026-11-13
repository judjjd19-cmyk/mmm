"""Original prompt coverage cannot depend on an AI terminal marker."""
from minecraft_mod_ai import request_scope


def _feature(status, *, quote="", statement=""):
    return {
        "status": status,
        "source_quote": quote,
        "statement": statement,
        "search_query": statement[:96],
        "implementation_role": "gameplay",
    }


def test_premature_model_complete_keeps_original_uncategorized_request(monkeypatch):
    monkeypatch.setattr(request_scope, "_template_rag", lambda: None)
    monkeypatch.setattr(
        request_scope, "generate_fixed_template_value",
        lambda *_args, **_kwargs: _feature("complete"),
    )
    prompt = "Provide pastel sky ambience with persistent dusk coloring."
    scope = request_scope.author_request_scope(object(), prompt)
    assert scope["requirements"]
    assert any(record.get("source_recovery") for record in scope["requirements"])
    assert prompt in " ".join(row["source_span"]["text"]
                              for row in scope["requirements"])


def test_early_complete_preserves_unquoted_tail_after_valid_feature(monkeypatch):
    monkeypatch.setattr(request_scope, "_template_rag", lambda: None)
    calls = 0

    def answer(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return _feature(
                "feature", quote="Pastel sky",
                statement="Pastel sky",
            )
        return _feature("complete")

    monkeypatch.setattr(request_scope, "generate_fixed_template_value", answer)
    scope = request_scope.author_request_scope(
        object(), "Pastel sky with a custom, exact palette invariant.")
    assert any(
        "palette invariant" in row["source_span"]["text"]
        for row in scope["requirements"]
    )


def test_nonempty_complete_envelope_cannot_silently_drop_source(monkeypatch):
    monkeypatch.setattr(request_scope, "_template_rag", lambda: None)
    monkeypatch.setattr(
        request_scope, "generate_fixed_template_value",
        lambda *_args, **_kwargs: _feature(
            "complete", statement="unverified information"),
    )
    prompt = "Implement faithful source behavior."
    scope = request_scope.author_request_scope(object(), prompt)
    assert scope["requirements"]
    assert all(row["source_span"]["text"] in prompt
               for row in scope["requirements"])
