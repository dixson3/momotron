"""Project acpx session metadata into graph receipts."""


def _ax(show: dict | None) -> dict:
    ax = show.get("acpx") if isinstance(show, dict) else None
    return ax if isinstance(ax, dict) else {}


def native_view(show: dict | None) -> dict:
    """Bounded projection of ``acpx sessions show --format json`` for receipts (no message
    history, no environment, no credentials; the model list is summarized)."""
    if not isinstance(show, dict):
        return {"available": False}
    ax = _ax(show)
    models = ax.get("available_models") or []
    return {
        "available": True,
        "acpx_record_id": show.get("acpxRecordId"),
        "acp_session_id": show.get("acpSessionId"),
        "agent_session_id": show.get("agentSessionId"),
        "closed": show.get("closed"),
        "current_model_id": ax.get("current_model_id"),
        "model_control": ax.get("model_control"),
        "available_model_count": len(models) if isinstance(models, list) else None,
        "config_option_ids": sorted(str(o["id"]) for o in _options(show)),
        "usage_tokens": usage_tokens(show),  # reported by acpx, else None (unknown)
    }


def _options(show: dict | None) -> list[dict]:
    return [o for o in (_ax(show).get("config_options") or []) if isinstance(o, dict) and o.get("id")]


def usage_tokens(show: dict | None) -> int | None:
    """Total tokens acpx reports for the session, or ``None`` (unknown) — never estimated."""
    usage = show.get("cumulative_token_usage") if isinstance(show, dict) else None
    if isinstance(usage, dict):
        total = usage.get("total_tokens", usage.get("totalTokens"))
        return total if isinstance(total, int) else None
    return None
