"""The clan roster is mirrored from Wise Old Man; changes are recorded and reported to staff."""
import pytest

from app import app, db
from helper import wise_old_man
from models.clan_roster import ClanAccount, ClanRosterEvent
from models.models import Users
from services import clan_roster


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as client:
        with app.app_context():
            db.create_all()
            yield client
            db.session.remove()
            db.drop_all()


@pytest.fixture
def wom(monkeypatch):
    """The member list Wise Old Man will return; tests edit it between syncs."""
    members = []
    monkeypatch.setattr(wise_old_man, "fetch_group_members", lambda: [dict(m) for m in members])
    return members


@pytest.fixture
def sent(monkeypatch):
    messages = []
    monkeypatch.setattr(clan_roster, "discord_sync_enabled", lambda: True)
    monkeypatch.setattr(clan_roster, "send_discord_channel_message",
                        lambda message, **kwargs: messages.append(message) or True)
    return messages


def member(player_id, rsn, role="iron"):
    return {"player_id": player_id, "rsn": rsn, "role": role}


def user(discord_id, name, **fields):
    fields = {"is_member": True, "alt_names": [], "previous_names": [], **fields}
    row = Users(discord_id=discord_id, runescape_name=name, **fields)
    db.session.add(row)
    db.session.commit()
    return row


def baseline(wom, *members):
    wom[:] = members
    assert clan_roster.sync_roster()["result"] == "baseline"


def sync(wom, *members):
    wom[:] = members
    result = clan_roster.sync_roster()
    assert result["result"] == "synced"
    return result


def account(rsn):
    return clan_roster.find_account(rsn)


def test_first_sync_stores_the_roster_without_reporting_every_member(client, wom, sent):
    zezima = user("1", "Zezima")
    baseline(wom, member(10, "zezima", "owner"), member(11, "Stranger"), member(12, "Zez Alt", "miner"))

    assert ClanRosterEvent.query.count() == 0
    assert account("Zezima").user_id == zezima.id  # mains are matched to site users by name
    assert account("Stranger").user_id is None
    assert account("Zez Alt").is_alt and account("Zez Alt").user_id is None  # alts are never guessed
    (message,) = sent
    assert "3 accounts in the clan (2 mains, 1 alts" in message
    assert "1 mains match no site account and 1 alts have no owner linked" in message
    assert "<https://stabilityosrs.com/clan>" in message


def test_main_name_change_is_applied_to_the_site_user(client, wom, sent):
    zezima = user("1", "Zezima", previous_names=["Zez"])
    baseline(wom, member(10, "Zezima"), member(11, "Other"))

    assert sync(wom, member(10, "New Zezima"), member(11, "Other"))["events"] == 1

    assert zezima.runescape_name == "New Zezima"
    assert zezima.previous_names == ["Zez", "Zezima"]
    assert sent[-1].endswith("- **Zezima** changed name to **New Zezima** (<@1> (New Zezima)).")
    assert ClanRosterEvent.query.one().notified_at is not None


def test_capitalisation_and_separator_changes_are_not_name_changes(client, wom, sent):
    user("1", "Iron_Man")
    baseline(wom, member(10, "Iron_Man"), member(11, "Other"))
    assert sync(wom, member(10, "iron man"), member(11, "Other"))["events"] == 0
    assert account("iron man").rsn == "iron man"


def test_name_change_does_not_take_a_name_another_user_holds(client, wom, sent):
    zezima = user("1", "Zezima")
    user("2", "Taken")
    baseline(wom, member(10, "Zezima"), member(11, "Other"))

    sync(wom, member(10, "Taken"), member(11, "Other"))

    assert zezima.runescape_name == "Zezima"
    assert "Site name not updated: Taken is already the site name of <@2>." in sent[-1]


def test_alt_is_linked_by_staff_and_its_name_change_follows_the_owner(client, wom, sent):
    zezima = user("1", "Zezima")
    baseline(wom, member(10, "Zezima"), member(12, "Zez Alt", "miner"))

    response = client.post("/clan/roster/link", json={"rsn": "zez alt", "discord_id": "1"})
    assert response.status_code == 200
    assert response.json["data"]["owner"] == {"discord_id": "1", "runescape_name": "Zezima"}
    assert zezima.alt_names == ["Zez Alt"]

    sync(wom, member(10, "Zezima"), member(12, "Zez Miner", "miner"))
    assert zezima.alt_names == ["Zez Miner"]
    assert zezima.previous_names == []
    assert "**Zez Alt** changed name to **Zez Miner** (alt of <@1> (Zezima))." in sent[-1]

    assert client.post("/clan/roster/unlink", json={"rsn": "Zez Miner"}).status_code == 200
    assert zezima.alt_names == [] and account("Zez Miner").user_id is None


def test_link_errors(client, wom, sent):
    user("1", "Zezima")
    user("2", "Durial")
    baseline(wom, member(10, "Zezima"), member(12, "Durial", "miner"))

    assert client.post("/clan/roster/link", json={"discord_id": "1"}).status_code == 400
    assert client.post("/clan/roster/link", json={"rsn": "Nobody", "discord_id": "1"}).status_code == 404
    assert client.post("/clan/roster/link", json={"rsn": "Zezima", "discord_id": "999"}).status_code == 404
    # An alt can't be given to someone else when its name is another user's site name.
    assert client.post("/clan/roster/link", json={"rsn": "Durial", "discord_id": "1"}).status_code == 409


def test_leaving_is_reported_and_the_site_user_is_left_alone(client, wom, sent):
    zezima = user("1", "Zezima")
    others = [member(20 + i, f"Other {i}") for i in range(3)]
    baseline(wom, member(10, "Zezima"), member(12, "Zez Alt", "miner"), *others)
    clan_roster.link_account(account("Zez Alt"), zezima)
    db.session.commit()

    sync(wom, *others)

    assert zezima.is_member is True and zezima.alt_names == ["Zez Alt"]
    assert not account("Zezima").in_clan and account("Zezima").left_at is not None
    assert "- **Zezima** left the clan. <@1> (Zezima) is still a member on the site." in sent[-1]
    assert "- **Zez Alt** left the clan (alt of <@1> (Zezima))." in sent[-1]


def test_joins_say_whether_the_account_is_accounted_for(client, wom, sent):
    user("1", "Zezima")
    baseline(wom, member(11, "Other"))

    sync(wom, member(11, "Other"), member(10, "Zezima"), member(13, "Stranger"), member(12, "New Alt", "miner"))

    assert "- **Zezima** joined the clan. Site account: <@1> (Zezima)." in sent[-1]
    assert "- **Stranger** joined the clan. No site account has this name." in sent[-1]
    assert "- **New Alt** joined as an alt (Miner). No owner linked yet." in sent[-1]

    # Leaving and coming back is a join again, with the owner remembered.
    sync(wom, member(11, "Other"), member(13, "Stranger"), member(12, "New Alt", "miner"))
    sync(wom, member(11, "Other"), member(13, "Stranger"), member(12, "New Alt", "miner"), member(10, "Zezima"))
    assert sent[-1].endswith("- **Zezima** joined the clan. Site account: <@1> (Zezima).")


def test_main_is_linked_once_its_owner_makes_a_site_account(client, wom, sent):
    baseline(wom, member(10, "Zezima"), member(11, "Other"))
    zezima = user("1", "Zezima")
    assert sync(wom, member(10, "Zezima"), member(11, "Other"))["events"] == 0
    assert account("Zezima").user_id == zezima.id


def test_gaining_or_losing_the_miner_rank_is_reported(client, wom, sent):
    baseline(wom, member(10, "Zezima"), member(11, "Other"))
    sync(wom, member(10, "Zezima", "miner"), member(11, "Other"))
    assert "**Zezima** was given the Miner rank and now counts as an alt." in sent[-1]
    sync(wom, member(10, "Zezima", "deputy_owner"), member(11, "Other"))
    assert "**Zezima** no longer has the Miner rank (now deputy owner)" in sent[-1]
    # Other rank changes are stored quietly.
    assert sync(wom, member(10, "Zezima", "iron"), member(11, "Other"))["events"] == 0
    assert account("Zezima").role == "iron"


def test_wise_old_man_merging_two_players_reads_as_one_name_change(client, wom, sent):
    """A name change WOM first saw as "old left, new joined", then merged."""
    zezima = user("1", "Zezima")
    baseline(wom, member(10, "Zezima"), member(11, "Other"))
    sync(wom, member(11, "Other"), member(20, "New Zezima"))
    del sent[:]

    assert sync(wom, member(11, "Other"), member(10, "New Zezima"))["events"] == 1

    assert zezima.runescape_name == "New Zezima" and zezima.previous_names == ["Zezima"]
    assert ClanAccount.query.filter_by(wom_player_id=20).count() == 0
    assert sent == ["Clan roster changes (in game, from Wise Old Man): <https://stabilityosrs.com/clan>\n"
                    "- **Zezima** changed name to **New Zezima** (<@1> (New Zezima))."]


def test_bad_wise_old_man_data_changes_nothing(client, wom, sent, monkeypatch):
    baseline(wom, member(10, "A"), member(11, "B"), member(12, "C"))

    wom[:] = [member(10, "A")]  # two of three gone at once
    result = clan_roster.sync_roster()
    assert result["result"] == "failed" and "2 of 3" in result["reason"]
    wom[:] = []
    assert clan_roster.sync_roster()["result"] == "failed"
    assert ClanAccount.query.filter_by(in_clan=True).count() == 3 and ClanRosterEvent.query.count() == 0

    def down():
        raise wise_old_man.WomError("Wise Old Man is down")
    monkeypatch.setattr(wise_old_man, "fetch_group_members", down)
    assert clan_roster.sync_roster() == {"result": "failed", "reason": "Wise Old Man is down"}

    monkeypatch.setattr(wise_old_man, "fetch_group_members", lambda: None)
    assert clan_roster.sync_roster() == {"result": "disabled"}


def test_events_that_could_not_be_posted_go_out_with_the_next_sync(client, wom, sent, monkeypatch):
    baseline(wom, member(10, "A"), member(11, "B"), member(12, "C"))
    monkeypatch.setattr(clan_roster, "send_discord_channel_message", lambda message, **kwargs: False)
    assert sync(wom, member(10, "A"), member(11, "B"))["notified"] == "failed"
    assert ClanRosterEvent.query.one().notified_at is None

    monkeypatch.setattr(clan_roster, "send_discord_channel_message",
                        lambda message, **kwargs: sent.append(message) or True)
    assert sync(wom, member(10, "A"), member(11, "B"))["notified"] == "sent"
    assert "- **C** left the clan. No site account was linked." in sent[-1]


def test_many_events_are_split_across_messages(client, wom, sent):
    baseline(wom, member(1, "Founder"))
    sync(wom, member(1, "Founder"), *[member(100 + i, f"Player number {i:03d}") for i in range(80)])
    changes = sent[1:]
    assert len(changes) > 1 and all(len(message) <= 1900 for message in changes)
    assert sum(message.count("joined the clan") for message in changes) == 80
    assert ClanRosterEvent.query.filter_by(notified_at=None).count() == 0


def test_nothing_is_posted_where_no_bot_is_deployed(client, wom, monkeypatch):
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_NAME", raising=False)
    post = []
    monkeypatch.setattr(clan_roster, "send_discord_channel_message", lambda *a, **k: post.append(a) or True)
    baseline(wom, member(10, "A"), member(11, "B"))
    assert sync(wom, member(10, "A"), member(11, "B"), member(12, "C"))["notified"] == "skipped"
    assert post == []


def test_roster_endpoints(client, wom, sent):
    user("1", "Zezima")
    user("2", "Sitemember")  # a member on the site who isn't in the clan in game
    baseline(wom, member(10, "Zezima"), member(11, "Stranger"), member(12, "Zez Alt", "miner"))
    sync(wom, member(10, "Zezima"), member(12, "Zez Alt", "miner"))

    assert client.post("/clan/roster/sync").json["result"] == "synced"
    assert [a["rsn"] for a in client.get("/clan/roster").json["data"]] == ["Zez Alt", "Zezima"]
    assert len(client.get("/clan/roster?include_left=true").json["data"]) == 3
    assert client.get("/clan/roster/summary").json["data"] == {
        "accounts": 2, "mains": 1, "alts": 1,
        "unlinked_mains": [], "unlinked_alts": ["Zez Alt"],
        "members_not_in_clan": [{"discord_id": "2", "runescape_name": "Sitemember"}],
    }
    (event,) = client.get("/clan/roster/events").json["data"]
    assert (event["type"], event["rsn"], event["owner"]) == ("left", "Stranger", None)


def test_wise_old_man_response_is_reduced_to_id_name_and_role(monkeypatch, mocker):
    monkeypatch.setenv("WOM_GROUP_ID", "5932")
    response = mocker.Mock()
    response.json.return_value = {"memberships": [
        {"role": "miner", "player": {"id": 7, "username": "zez alt", "displayName": "Zez Alt"}}]}
    get = mocker.patch("helper.wise_old_man.requests.get", return_value=response)

    assert wise_old_man.fetch_group_members() == [{"player_id": 7, "rsn": "Zez Alt", "role": "miner"}]
    assert get.call_args.args[0] == "https://api.wiseoldman.net/v2/groups/5932"

    response.json.return_value = {"message": "Group not found."}
    with pytest.raises(wise_old_man.WomError):
        wise_old_man.fetch_group_members()
    monkeypatch.delenv("WOM_GROUP_ID")
    assert wise_old_man.fetch_group_members() is None
