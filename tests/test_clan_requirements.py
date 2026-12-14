from helper import application_notifications, clan_requirements
from helper.clan_requirements import combat_level, evaluate_requirements, total_level

COMBAT_SKILLS = ("Attack", "Defence", "Strength", "Hitpoints", "Ranged", "Prayer", "Magic")
SKILL_COUNT = 24


def _levels(combat=99, other=99, **overrides):
    levels = {name: combat for name in COMBAT_SKILLS}
    levels.update({f"Skill{i}": other for i in range(SKILL_COUNT - len(COMBAT_SKILLS))})
    levels.update(overrides)
    levels["Overall"] = sum(v for k, v in levels.items() if k != "Overall")
    return levels


def test_combat_level_maxed():
    assert combat_level(_levels()) == 126


def test_combat_level_fresh_account():
    assert combat_level(_levels(combat=1, Hitpoints=10)) == 3


def test_combat_level_uses_strongest_style():
    # 99 magic, 1 attack/strength/ranged: 0.25*(99+99+49) + 0.325*148 = 109.85
    assert combat_level(_levels(Attack=1, Strength=1, Ranged=1)) == 109


def test_total_level_falls_back_to_sum_when_overall_unranked():
    levels = _levels(combat=50, other=50)
    levels["Overall"] = 1
    assert total_level(levels) == 50 * SKILL_COUNT


def test_evaluate_requirements_defaults(monkeypatch):
    monkeypatch.delenv("CLAN_MIN_TOTAL_LEVEL", raising=False)
    monkeypatch.delenv("CLAN_MIN_COMBAT_LEVEL", raising=False)
    results = {r.name: r for r in evaluate_requirements(_levels(combat=99, other=60))}
    assert results["Combat level"].required == 110 and results["Combat level"].met
    assert results["Total level"].required == 1750
    assert results["Total level"].actual == 99 * 7 + 60 * 17  # 1713
    assert not results["Total level"].met


def test_requirements_configurable_by_env(monkeypatch):
    monkeypatch.setenv("CLAN_MIN_TOTAL_LEVEL", "1700")
    results = {r.name: r for r in evaluate_requirements(_levels(combat=99, other=60))}
    assert results["Total level"].met


def test_check_returns_none_when_hiscores_unavailable(monkeypatch):
    def boom(*args, **kwargs):
        raise clan_requirements.requests.exceptions.ConnectionError("down")
    monkeypatch.setattr(clan_requirements.requests, "get", boom)
    assert clan_requirements.check_clan_requirements("Zezima") is None


def test_clan_notification_goes_to_application_channel(monkeypatch):
    sent = []
    monkeypatch.setattr(application_notifications, "discord_sync_enabled", lambda: True)
    monkeypatch.setattr(application_notifications, "check_clan_requirements",
                        lambda name: evaluate_requirements(_levels(combat=99, other=60)))
    monkeypatch.setattr(application_notifications, "send_discord_channel_message",
                        lambda message, **kwargs: sent.append((message, kwargs)) or True)

    class App:
        runescape_name = "Zezima"
        user_id = "123"

    application_notifications.notify_clan_application(App(), "555")

    assert len(sent) == 1
    message, kwargs = sent[0]
    assert kwargs == {"channel_id": "555", "mention_roles": ["Staff"]}
    assert "Does not meet the minimum requirements" in message
    assert "Total level: 1713 (minimum 1750) - **below minimum**" in message
    assert "Combat level: 126 (minimum 110)\n" in message


def test_clan_notification_falls_back_to_shared_channel(monkeypatch):
    sent = []
    monkeypatch.setattr(application_notifications, "discord_sync_enabled", lambda: True)
    monkeypatch.setattr(application_notifications, "check_clan_requirements", lambda name: None)
    monkeypatch.setattr(application_notifications, "send_discord_channel_message",
                        lambda message, **kwargs: sent.append((message, kwargs)) or True)

    class App:
        runescape_name = "Zezima"
        user_id = "123"

    application_notifications.notify_clan_application(App(), None)

    message, kwargs = sent[0]
    assert kwargs["channel_name"] == "new-applications" and kwargs["category"] == "Applications"
    assert "manual check" in message
