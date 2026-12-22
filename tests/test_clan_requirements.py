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
    referral = "Reddit"
    reason = "I want to learn to PvM"
    goals = None
    staff_ping_message_id = None


def _capture_messages(monkeypatch):
    """Records every channel message as (message, kwargs). Each gets a message ID: m1, m2, ..."""
    sent = []

    def post(message, **kwargs):
        sent.append((message, kwargs))
        return {"channel_id": "555", "message_id": f"m{len(sent)}"}

    monkeypatch.setattr(application_notifications, "discord_sync_enabled", lambda: True)
    monkeypatch.setattr(application_notifications, "post_discord_channel_message", post)
    monkeypatch.setattr(application_notifications, "send_discord_channel_message",
                        lambda message, **kwargs: post(message, **kwargs) is not None)
    return sent


def _capture_deletes(monkeypatch):
    deleted = []
    monkeypatch.setattr(application_notifications, "delete_discord_channel_message",
                        lambda channel_id, message_id: deleted.append((channel_id, message_id)) or True)
    return deleted


def _capture_adds(monkeypatch, result=True):
    added = []
    monkeypatch.setattr(application_notifications, "add_discord_channel_member",
                        lambda user_id, **kwargs: added.append((user_id, kwargs)) or result)
    return added


def _trial_board_channel(monkeypatch, channel_id="777"):
    monkeypatch.setattr(application_notifications, "trial_board_channel_id", lambda: channel_id)


def test_below_requirements_posts_answers_and_pings_staff_in_trial_board(monkeypatch):
    sent = _capture_messages(monkeypatch)
    added = _capture_adds(monkeypatch)
    _trial_board_channel(monkeypatch)
    application = _App()

    application_notifications.notify_clan_application(application, evaluate_requirements(_levels(combat=99, other=60)))

    assert added == []  # told by DM; not let into the channel
    assert len(sent) == 2
    answers, kwargs = sent[0]
    assert kwargs == {"channel_id": "555"}
    assert "**What is your OSRS username?**\nZezima" in answers
    assert "**How did you hear about us?**\nReddit" in answers
    assert "**Why do you want to join?**\nI want to learn to PvM" in answers
    assert "**What are your in-game goals?**\nNo answer" in answers
    assert "applications?tab=" not in answers

    message, kwargs = sent[1]
    assert kwargs == {"channel_id": "777", "mention_roles": ["Staff"]}
    assert "in <#555>" in message
    assert "Does not meet the minimum requirements" in message
    assert "Total level: 1713 (minimum 1750) - **below minimum**" in message
    assert "Combat level: 126 (minimum 110)\n" in message
    assert "can only be rejected" in message
    assert application.staff_ping_message_id is None


def test_applicant_is_added_and_pinged_in_their_channel_and_staff_in_trial_board(monkeypatch):
    sent = _capture_messages(monkeypatch)
    added = _capture_adds(monkeypatch)
    _trial_board_channel(monkeypatch)
    application = _App()
    application.meets_requirements = True

    application_notifications.notify_clan_application(application, None)

    assert added == [("123", {"channel_id": "555"})]
    assert [kwargs for _, kwargs in sent] == [
        {"channel_id": "555"},
        {"channel_id": "555", "mention_users": ["123"]},
        {"channel_id": "777", "mention_roles": ["Staff"]},
    ]
    assert sent[1][0].startswith("Hey <@123>, thanks for applying")
    assert "added to their application channel" in sent[2][0]


def test_staff_told_when_applicant_could_not_be_added(monkeypatch):
    sent = _capture_messages(monkeypatch)
    _capture_adds(monkeypatch, result=False)
    _trial_board_channel(monkeypatch)
    application = _App()
    application.meets_requirements = True

    application_notifications.notify_clan_application(application, None)

    assert [kwargs for _, kwargs in sent] == [{"channel_id": "555"}, {"channel_id": "777", "mention_roles": ["Staff"]}]
    assert "couldn't be added" in sent[1][0]


def test_applying_again_removes_a_staff_ping_left_in_the_channel(monkeypatch):
    sent = _capture_messages(monkeypatch)
    deleted = _capture_deletes(monkeypatch)
    _capture_adds(monkeypatch)
    _trial_board_channel(monkeypatch)
    application = _App()
    application.meets_requirements = True
    application.staff_ping_message_id = "old"

    application_notifications.notify_clan_application(application, None)

    assert deleted == [("555", "old")]
    assert application.staff_ping_message_id is None
    assert sent[-1][1]["channel_id"] == "777"


def test_staff_ping_falls_back_to_shared_channel_without_trial_board(monkeypatch):
    sent = _capture_messages(monkeypatch)
    _capture_adds(monkeypatch)
    _trial_board_channel(monkeypatch, None)
    application = _App()
    application.meets_requirements = True

    application_notifications.notify_clan_application(application, None)

    message, kwargs = sent[-1]
    assert kwargs["channel_name"] == "new-applications" and kwargs["mention_roles"] == ["Staff"]
    assert "in <#555>" in message


def test_trial_board_channel_is_off_when_trial_board_disabled(monkeypatch):
    monkeypatch.setenv("TRIAL_BOARD_ENABLED", "false")
    assert application_notifications.trial_board_channel_id() is None


def test_trial_board_channel_is_none_when_trial_board_not_set_up(monkeypatch):
    monkeypatch.setenv("TRIAL_BOARD_ENABLED", "true")
    monkeypatch.delenv("TRIAL_BOARD_GUILD_ID", raising=False)
    monkeypatch.setattr("services.trial_board_api.Settings.stored", classmethod(lambda cls, engine: None))
    from app import app
    with app.app_context():
        assert application_notifications.trial_board_channel_id() is None


def test_trial_board_channel_is_the_queue_channel(monkeypatch):
    from app import app
    from services.trial_board_api import Settings
    monkeypatch.setenv("TRIAL_BOARD_ENABLED", "true")
    monkeypatch.setattr(Settings, "load", classmethod(lambda cls, engine: Settings(1, 777, 888, [2], [3])))
    with app.app_context():
        assert application_notifications.trial_board_channel_id() == "777"


def test_long_answers_are_split_to_fit_discord_messages():
    application = _App()
    application.reason = "~" * 3000
    application.goals = "b" * 1500

    messages = application_messages.application_answers(application)

    assert len(messages) > 1
    assert all(len(message) <= 2000 for message in messages)
    assert "".join(messages).count("~") == 3000


def test_clan_notification_falls_back_to_shared_channel(monkeypatch):
    sent = _capture_messages(monkeypatch)
    _trial_board_channel(monkeypatch, None)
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


def test_invitation_deletes_the_staff_ping_before_the_applicant_is_added(monkeypatch):
    _capture_messages(monkeypatch)
    order = []
    monkeypatch.setattr(application_notifications, "delete_discord_channel_message",
                        lambda channel_id, message_id: order.append(("delete", channel_id, message_id)) or True)
    monkeypatch.setattr(application_notifications, "add_discord_channel_member",
                        lambda user_id, **kwargs: order.append(("add", user_id)) or True)
    application = _App()
    application.staff_ping_message_id = "999"

    assert application_notifications.send_clan_invitation(application) is True

    assert order == [("delete", "555", "999"), ("add", "123")]
    assert application.staff_ping_message_id is None


def test_invitation_still_sent_when_the_staff_ping_cannot_be_deleted(monkeypatch):
    sent = _capture_messages(monkeypatch)
    monkeypatch.setattr(application_notifications, "delete_discord_channel_message",
                        lambda channel_id, message_id: False)
    monkeypatch.setattr(application_notifications, "add_discord_channel_member", lambda user_id, **kwargs: True)
    application = _App()
    application.staff_ping_message_id = "999"

    assert application_notifications.send_clan_invitation(application) is True
    assert len(sent) == 1
    assert application.staff_ping_message_id == "999"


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


def _capture_dms(monkeypatch, result=True):
    dms = []
    monkeypatch.setattr(application_notifications, "send_discord_dm",
                        lambda user_id, message: dms.append((user_id, message)) or result)
    return dms


def test_rejection_is_posted_in_the_application_channel_and_dmed(monkeypatch):
    sent = _capture_messages(monkeypatch)
    dms = _capture_dms(monkeypatch)

    assert application_notifications.send_rejection_message(_App(), "Not active enough yet") is True

    (message, kwargs), = sent
    assert kwargs == {"channel_id": "555", "mention_users": ["123"]}
    assert message.startswith("Hey <@123>, thanks for applying")
    assert "for the following reason:\n\nNot active enough yet" in message
    assert dms == [("123", message)]


def test_rejection_is_not_posted_by_channel_name(monkeypatch):
    """Without a channel on record, addressing one by name would create it."""
    sent = _capture_messages(monkeypatch)
    dms = _capture_dms(monkeypatch)
    application = _App()
    application.discord_channel_id = None

    assert application_notifications.send_rejection_message(application, None) is True
    assert sent == [] and len(dms) == 1


def test_rejection_dm_still_sent_when_the_channel_post_fails(monkeypatch):
    monkeypatch.setattr(application_notifications, "send_discord_channel_message", lambda message, **kwargs: False)
    dms = _capture_dms(monkeypatch)

    assert application_notifications.send_rejection_message(_App(), "Below reqs") is True
    assert len(dms) == 1


def test_rejection_reports_failure_when_neither_got_through(monkeypatch):
    def boom(message, **kwargs):
        raise RuntimeError("bot down")
    monkeypatch.setattr(application_notifications, "send_discord_channel_message", boom)
    _capture_dms(monkeypatch, result=False)

    assert application_notifications.send_rejection_message(_App(), "Below reqs") is False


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
