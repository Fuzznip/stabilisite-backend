"""Message templates sent to clan applicants in Discord. Edit the copy here."""

# Channel trialists post in when looking for a vouch.
TRIAL_VOUCH_CHANNEL_ID = "1257445336234987640"

# Sent in the applicant's application channel when staff accept the application.
# Discord caps a message at 2000 characters.
INVITATION = """Hey {mention}! We have reviewed your application and would like to extend an invitation to you in game. Here's what we need:

__1. Get invited into the in-game clan chat.__ Ping any staff in game or in this thread for the invite. Once accepted, your 2 week trial process begins.

__2. Begin the Trial Process.__ To pass a trial, you have to complete two runs of Chambers of Xeric, Theatre of Blood OR Tombs of Amascut with an existing clan member. You don't HAVE to talk if you're shy, but at minimum being able to listen in to voice calls is highly recommended. If you were referred by clanmates, they **__cannot__** give you a vouch.

Here are 3 tips to ask clan members for your vouches:
- Hop into voice if you see others on and ask if anyone's able to trial with you.
- Post in the <#{vouch_channel}> channel that you're a trialist looking for a vouch.
- Post in the in-game clan chat. Less reliable but still works!

__3. Existing Member Gives You a Vouch.__ The clan member(s) you run with will DM staff they vouch for you, and staff will post here as confirmation.
- IMPORTANT: Please stay proactive and directly ask clan members to DM staff your vouch. **Assume if you don't see the confirmation message in this channel, staff isn't aware of the vouches and they won't count.**

__4. Become a Full Member!__ Once 2 vouches are complete, you will be accepted as the Quester rank!

## Let us know here when you would like to start your trial process and we can invite you in-game."""

# Sent in the applicant's application channel, under their answers, as soon as they apply.
RECEIVED = (
    "Hey {mention}, thanks for applying to Stability! Your application is above. "
    "Staff will review it and reply in this channel. "
    "If you have any questions in the meantime, feel free to ask them here."
)

# Sent to the applicant when their account is below the minimum requirements.
BELOW_REQUIREMENTS = (
    "Hey {mention}, unfortunately you don't meet the minimum requirements to join the clan. "
    "Our current minimum requirements are that you have **{min_total} total level** and **{min_combat} Combat**. "
    "The hiscores show **{name}** at {total} total level and {combat} combat. "
    "Feel free to continue using the resources in the discord and guest in the cc, "
    "but we can't accept you into the clan until you meet those minimum requirements. "
    "You're welcome to apply again once you do."
)

# Sent when staff reject a clan application: posted in the application channel and DMed to the applicant.
REJECTED = (
    "Hey {mention}, thanks for applying to Stability. "
    "Unfortunately your application was not accepted at this time{because}\n\n"
    "If you have any questions, please reach out to a staff member."
)


# The application form's questions, posted with the applicant's answers in their
# application channel: (application field, question). Keep in step with the site's form.
APPLICATION_QUESTIONS = (
    ("runescape_name", "What is your OSRS username?"),
    ("referral", "How did you hear about us?"),
    ("reason", "Why do you want to join?"),
    ("goals", "What are your in-game goals?"),
)
# Discord caps a message at 2000 characters.
MESSAGE_LIMIT = 1900


def application_answers(application) -> list:
    """The applicant's answers to the form, as one or more messages that each fit in Discord."""
    blocks = [f"Application from **{application.runescape_name}** (<@{application.user_id}>)"]
    for field, question in APPLICATION_QUESTIONS:
        answer = (getattr(application, field, None) or "").strip() or "No answer"
        block = f"**{question}**\n{answer}"
        # An answer too long for one message is cut into pieces.
        blocks += [block[i:i + MESSAGE_LIMIT] for i in range(0, len(block), MESSAGE_LIMIT)]

    messages, current = [], ""
    for block in blocks:
        if current and len(current) + len(block) + 2 > MESSAGE_LIMIT:
            messages.append(current)
            current = ""
        current = f"{current}\n\n{block}" if current else block
    return messages + [current]


def received(user_id: str) -> str:
    return RECEIVED.format(mention=f"<@{user_id}>")


def invitation(user_id: str) -> str:
    return INVITATION.format(mention=f"<@{user_id}>", vouch_channel=TRIAL_VOUCH_CHANNEL_ID)


def below_requirements(user_id: str, runescape_name: str, total: int, combat: int,
                       min_total: int, min_combat: int) -> str:
    return BELOW_REQUIREMENTS.format(mention=f"<@{user_id}>", name=runescape_name, total=total, combat=combat,
                                     min_total=min_total, min_combat=min_combat)


def rejected(user_id: str, reason: str = None) -> str:
    """`reason` is what staff wrote on the site; left out of the message when they gave none."""
    because = f" for the following reason:\n\n{reason.strip()}" if reason and reason.strip() else "."
    return REJECTED.format(mention=f"<@{user_id}>", because=because)
