from helper import application_messages, application_notifications, clan_requirements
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


class _App:
    runescape_name = "Zezima"
    user_id = "123"
    discord_channel_id = "555"
    meets_requirements = False
    total_level = 1713
    combat_level = 126


def _capture_messages(monkeypatch):
    sent = []
    monkeypatch.setattr(application_notifications, "discord_sync_enabled", lambda: True)
    monkeypatch.setattr(application_notifications, "send_discord_channel_message",
                        lambda message, **kwargs: sent.append((message, kwargs)) or True)
    return sent


def test_clan_notification_goes_to_application_channel(monkeypatch):
    sent = _capture_messages(monkeypatch)

    application_notifications.notify_clan_application(_App(), evaluate_requirements(_levels(combat=99, other=60)))

    assert len(sent) == 1
    message, kwargs = sent[0]
    assert kwargs == {"channel_id": "555", "mention_roles": ["Staff"]}
    assert "Does not meet the minimum requirements" in message
    assert "Total level: 1713 (minimum 1750) - **below minimum**" in message
    assert "Combat level: 126 (minimum 110)\n" in message
    assert "can only be rejected" in message


def test_clan_notification_falls_back_to_shared_channel(monkeypatch):
    sent = _capture_messages(monkeypatch)
    application = _App()
    application.discord_channel_id = None
    application.meets_requirements = None

    application_notifications.notify_clan_application(application, None)

    message, kwargs = sent[0]
    assert kwargs["channel_name"] == "new-applications" and kwargs["category"] == "Applications"
    assert "manual check" in message
    assert "sends them the invitation" in message


def test_invitation_adds_applicant_then_pings_them(monkeypatch):
    sent = _capture_messages(monkeypatch)
    added = []
    monkeypatch.setattr(application_notifications, "add_discord_channel_member",
                        lambda user_id, **kwargs: added.append((user_id, kwargs)) or True)

    assert application_notifications.send_clan_invitation(_App()) is True

    assert added == [("123", {"channel_id": "555"})]
    message, kwargs = sent[0]
    assert kwargs == {"channel_id": "555", "mention_users": ["123"]}
    assert message.startswith("Hey <@123>!")


def test_invitation_not_sent_when_applicant_cannot_be_added(monkeypatch):
    sent = _capture_messages(monkeypatch)
    monkeypatch.setattr(application_notifications, "add_discord_channel_member", lambda user_id, **kwargs: False)

    assert application_notifications.send_clan_invitation(_App()) is False
    assert sent == []


def test_older_applications_address_their_channel_by_name():
    application = _App()
    application.discord_channel_id = None
    assert application_notifications.clan_application_channel(application) == {
        "channel_name": "Zezima-application", "category": "Applications"}


def test_invitation_fits_in_one_discord_message():
    assert len(application_messages.invitation("123456789012345678901")) <= 2000


def test_below_requirements_message_states_minimums_and_levels(monkeypatch):
    monkeypatch.delenv("CLAN_MIN_TOTAL_LEVEL", raising=False)
    monkeypatch.delenv("CLAN_MIN_COMBAT_LEVEL", raising=False)
    dms = []
    monkeypatch.setattr(application_notifications, "send_discord_dm",
                        lambda user_id, message: dms.append((user_id, message)) or True)

    assert application_notifications.send_below_requirements_message(_App()) is True

    user_id, message = dms[0]
    assert user_id == "123"
    assert "**1750 total level** and **110 Combat**" in message
    assert "**Zezima** at 1713 total level and 126 combat" in message
