from minisweagent.tools.contract_probes import check_role_stored


class FakeApi:
    """Stands in for api_coverage: one workspace, and a role route that either stores the role or only echoes it."""

    def __init__(self, stores_role: bool, answers: bool = True):
        self.stores_role, self.answers = stores_role, answers
        self.roles = {}
        self.rules = []

    def st(self, method, path, body=None, token=None):
        if path == "/api/auth/register":
            self.roles[7] = "member"
            return 201, {"token": "t7", "user": {"id": 7}}, ""
        if path.endswith("/join"):
            return 200, {}, ""
        if method == "PATCH":
            if not self.answers:
                return 0, {}, "TimeoutError: timed out"
            if self.stores_role:
                self.roles[7] = body["role"]
            return 200, {"member": {"user_id": 7, "role": body["role"]}}, ""
        if method == "GET":
            return 200, {"members": [{"user_id": 7, "role": self.roles[7]}]}, ""
        if method == "POST" and path.endswith("/channels"):
            return (201 if self.roles[7] in ("admin", "owner") else 403), {}, ""
        raise AssertionError(path)

    def rule(self, area, name, ok, detail=""):
        self.rules.append((name, ok))

    def skip(self, *args):
        self.rules.append(("skip", False))


def outcome(api):
    check_role_stored(api, "ws", 1, "owner-token", "abc")
    return [ok for _, ok in api.rules]


def test_stored_role_passes_all_three_rules():
    assert outcome(FakeApi(stores_role=True)) == [True, True, True]


def test_a_200_that_is_not_stored_fails_the_read_back_and_the_private_channel():
    assert outcome(FakeApi(stores_role=False)) == [True, False, False]


def test_a_route_that_never_answers_fails_the_first_rule():
    assert outcome(FakeApi(stores_role=False, answers=False))[0] is False
