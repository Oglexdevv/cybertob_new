# 🧠 Tests for the critical fix: rule-based time/date/calc/greeting
# matching used to use naive substring checks (e.g. `if "time" in msg`),
# which meant ANY message containing that word anywhere — including
# buried inside a normal sentence or essay — got hijacked into a
# useless canned reply instead of being processed normally. These tests
# lock in the fix: precise, whole-message-anchored matching.

def _signup_and_login(client, username="ruleuser"):
    client.post("/signup", json={"username": username, "password": "a_valid_password_123"})
    res = client.post("/login", json={"username": username, "password": "a_valid_password_123"})
    return res.json()["access_token"]


_ESSAY = (
    "Reading books is one of the most usefull habbits that a person can "
    "develope. It not only improves you're vocabulary, but it also helps "
    "people to think more clearly and understand different point of views. "
    "Books can takes us to places that we have never been before and teach "
    "us about history, science, and cultures. They also improve "
    "concentration, because reading require the brain to stay focus for a "
    "longer period of time. In todays world, where everyone is looking at "
    "there phones, this skill has become even more important."
)


def test_essay_containing_word_time_is_not_hijacked(client):
    token = _signup_and_login(client, "ruleuser1")
    headers = {"Authorization": f"Bearer {token}"}
    res = client.post("/chat", json={"message": _ESSAY}, headers=headers)
    assert res.status_code == 200
    assert "current time is" not in res.json()["response"].lower()


def test_real_time_request_still_works(client):
    token = _signup_and_login(client, "ruleuser2")
    headers = {"Authorization": f"Bearer {token}"}
    res = client.post("/chat", json={"message": "what time is it"}, headers=headers)
    assert "current time is" in res.json()["response"].lower()


def test_real_date_request_still_works(client):
    token = _signup_and_login(client, "ruleuser3")
    headers = {"Authorization": f"Bearer {token}"}
    res = client.post("/chat", json={"message": "what is the date"}, headers=headers)
    assert "date is" in res.json()["response"].lower()


def test_message_containing_word_date_is_not_hijacked(client):
    token = _signup_and_login(client, "ruleuser4")
    headers = {"Authorization": f"Bearer {token}"}
    res = client.post(
        "/chat",
        json={"message": "the candidate gave an outdated update on the mandate"},
        headers=headers,
    )
    assert "date is" not in res.json()["response"].lower()


def test_real_calc_request_still_works(client):
    token = _signup_and_login(client, "ruleuser5")
    headers = {"Authorization": f"Bearer {token}"}
    res = client.post("/chat", json={"message": "calc 2+2"}, headers=headers)
    assert "4" in res.json()["response"]  # Calculator returns "2+2 = 4"


def test_calculus_word_does_not_trigger_calculator(client):
    token = _signup_and_login(client, "ruleuser6")
    headers = {"Authorization": f"Bearer {token}"}
    res = client.post("/chat", json={"message": "calculus is hard"}, headers=headers)
    assert "Invalid expression" not in res.json()["response"]


def test_real_greeting_still_works(client):
    token = _signup_and_login(client, "ruleuser7")
    headers = {"Authorization": f"Bearer {token}"}
    res = client.post("/chat", json={"message": "hello"}, headers=headers)
    assert "Cybertob" in res.json()["response"]


def test_message_containing_hello_mid_sentence_not_hijacked(client):
    token = _signup_and_login(client, "ruleuser8")
    headers = {"Authorization": f"Bearer {token}"}
    res = client.post(
        "/chat",
        json={"message": "have you seen the movie hello dolly"},
        headers=headers,
    )
    assert res.json()["response"] != "Hello there! I am Cybertob."


# ── Identity awareness (the "who am I" fix) ──

def test_ai_engine_gives_no_name_guidance_when_unknown():
    from backend.core.ai_engine import AIEngine
    ai = AIEngine()
    messages = ai._build_messages("who am I", {"history": [], "known_facts": {}})
    combined = " ".join(m["content"] for m in messages if m["role"] == "system")
    assert "don't know their name yet" in combined
    assert "philosophical" in combined


def test_ai_engine_shares_known_name():
    from backend.core.ai_engine import AIEngine
    ai = AIEngine()
    messages = ai._build_messages("who am I", {"history": [], "known_facts": {"name": "Alex"}})
    combined = " ".join(m["content"] for m in messages if m["role"] == "system")
    assert "Alex" in combined