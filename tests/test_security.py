import pytest

from conftest import PW
from tara import db
from tara.security import AuthError, PermissionDenied, User, create_owner, create_user, login, require, \
    set_user_active, user_from_session, logout


def test_passwords_are_argon2(users):
    with db.connect() as conn:
        h = db.one(conn, "SELECT password_hash FROM users WHERE email='owner@test.in'")["password_hash"]
    assert h.startswith("$argon2")


def test_login_and_session(users):
    u, token = login("OWNER@test.in", PW)
    assert u.role == "OWNER"
    assert user_from_session(token).id == u.id
    logout(token)
    assert user_from_session(token) is None


def test_wrong_password_and_lockout(users):
    for _ in range(5):
        with pytest.raises(AuthError):
            login("cc@test.in", "wrong-password-1")
    with pytest.raises(AuthError, match="Too many"):
        login("cc@test.in", PW)


def test_no_second_owner_and_no_owner_via_ui(users):
    with pytest.raises(AuthError):
        create_owner("x@test.in", "X", PW)
    with pytest.raises(PermissionDenied):
        create_user(users["admin"], "y@test.in", "Y", "OWNER", PW)
    with pytest.raises(PermissionDenied):
        create_user(users["admin"], "z@test.in", "Z", "ADMIN", PW)


def test_weak_password_rejected(users):
    with pytest.raises(AuthError):
        create_user(users["owner"], "weak@test.in", "W", "APPROVER", "short1")


@pytest.mark.parametrize("who,perm,allowed", [
    ("cc", "review.decide", False), ("ap", "review.decide", True), ("ap", "schedule.manage", False),
    ("mm", "publish", False), ("admin", "publish", True), ("admin", "ads.activate", False),
    ("owner", "ads.activate", True), ("cc", "plan.create", False), ("mm", "plan.create", True),
    ("cc", "users.manage", False), ("mm", "connections.manage", False),
])
def test_permission_matrix(users, who, perm, allowed):
    if allowed:
        require(users[who], perm)
    else:
        with pytest.raises(PermissionDenied):
            require(users[who], perm)


def test_role_checked_from_db_not_session(users):
    stale = User(users["cc"].id, "cc@test.in", "cc", "OWNER")  # forged role in session
    with pytest.raises(PermissionDenied):
        require(stale, "publish")


def test_deactivated_user_blocked(users):
    set_user_active(users["owner"], users["mm"].id, False)
    with pytest.raises(PermissionDenied):
        require(users["mm"], "view")
    with pytest.raises(AuthError):
        login("mm@test.in", PW)
