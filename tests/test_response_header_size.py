"""Response headers must fit an untuned nginx buffer (the 10 Aug 2026 502).

Coverage and footprint returned 502 from nginx while point analysis worked.
nginx's own log gave the reason:

    upstream sent too big header while reading response header from upstream

Two things shared one response. /globe redirects to /globe_loading carrying the
entire query string in Location -- roughly 1.7 KB for a coverage run, sixty-odd
parameters -- and the Flask session cookie went out alongside it. The cookie
held the whole OIDC token dict: access_token, refresh_token, id_token and
userinfo, three JWTs. Together they overflowed nginx's response-header buffer,
which defaults to a single memory page.

Point analysis passes a handful of parameters, fit inside the buffer, and kept
working -- which is what made it look like an engine fault for a day.

nginx's buffers were raised to 16k as part of the fix, but these tests assert
against the STOCK size on purpose. The application should fit a default nginx;
depending on the tuning means the next deployment that misses it fails the same
way, and the generated conf did miss it until 10 August.
"""

import base64
import hashlib

import satellite_planner
from satellite_planner import APP

# nginx proxy_buffer_size defaults to one memory page. 4 KB is the smaller of
# the two common values -- assert against the pessimistic one.
NGINX_DEFAULT_BUFFER = 4096

# The coverage request from the incident, measured from the nginx error log.
# Footprint is comparable; point analysis is an order of magnitude shorter.
COVERAGE_QUERY = (
    "const_mode=synthetic&analysis_mode=coverage&num_planes=6&sats_per_plane=11"
    "&altitude_km=550&inclination_deg=53&raan_spacing=0&phase_offset=0"
    "&constellation_pattern=delta&duration_h=6&step_s=60"
    "&epoch=2026-08-11T05%3A36%3A24Z&eirp=70.0&rx_gain=0"
    "&system_noise_temp_k=290&bandwidth_hz=10000000&modulation=QPSK"
    "&code_rate=1&compute_pfd=false&pfd_limit_band=none&pfd_ref_bw_hz=1000000"
    "&frequency_ghz=17.7&antenna_model=gaussian&num_beams=1"
    "&antenna_pointing=Nadir&beamwidth_deg=4.5&aperture_radius_wl=10"
    "&max_gain_dbi=30&ln_db=-20&ellipticity_ratio=1.0&num_elements_x=8"
    "&num_elements_y=8&spacing_wl=0.5&element_exponent=1.3"
    "&clutter_mode=disable&clutter_values=%7B%2210%22%3A3%2C%2220%22%3A2%2C"
    "%2230%22%3A1%2C%2240%22%3A1.5%2C%2250%22%3A8%2C%2260%22%3A0.5%2C"
    "%2270%22%3A0.5%2C%2280%22%3A0.5%2C%2290%22%3A2%2C%2295%22%3A0%2C"
    "%22100%22%3A0%7D&clutter_fallback=0.0&atmospheric_mode=disable"
    "&availability_percent=99.0&additional_losses_db=2.0"
    "&polarization_loss_db=0.0&cov_lat=36.2&cov_lon=138.2&cov_side=1000"
    "&grid_granularity=25&min_el_deg=10&time_mult=5&refresh_sec=5"
    "&coverage_duration_h=0.25&coverage_step_s=30&country=japan"
    "&run_token=1786426759682-sfawt1y1"
)

def _fake_jwt(seed: str, payload_bytes: int = 820) -> str:
    """A JWT-shaped string of realistic length that does not compress.

    This matters more than it looks. Flask's session cookie is serialised by
    itsdangerous, which zlib-compresses the payload before signing. An earlier
    version of this file used "A" * 1100 as the token body; it compressed to
    almost nothing, and the two size assertions below passed even with the
    full token restored. Mutation testing caught it. Real JWTs are base64 of
    signed, largely random bytes and compress by almost nothing, so the body
    is derived from a hash chain -- deterministic across runs, incompressible
    like the real thing, and different per seed so the three tokens in one
    session cannot be deduplicated against each other.
    """
    blob = b""
    digest = seed.encode()
    while len(blob) < payload_bytes:
        digest = hashlib.sha256(digest).digest()
        blob += digest
    body = base64.urlsafe_b64encode(blob[:payload_bytes]).rstrip(b"=").decode()
    return "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9." + body + "." + body[:342]


# Keycloak access tokens carrying realm roles run to roughly this length. The
# session held three of them plus a userinfo dict.
FAT_TOKEN = {
    "userinfo": {"sub": "id-token-subject", "preferred_username": "alice"},
    "access_token": _fake_jwt("access"),
    "refresh_token": _fake_jwt("refresh"),
    "id_token": _fake_jwt("id"),
    "token_type": "Bearer",
    "expires_in": 300,
}

USERINFO = {
    "sub": "id-token-subject",
    "preferred_username": "alice",
    "email": "alice@example.com",
    "name": "Alice Example",
}


class _FakeKeycloak:
    def __init__(self, token, userinfo):
        self._token = token
        self._userinfo = userinfo

    def authorize_access_token(self):
        return self._token

    def get(self, _url):
        payload = self._userinfo

        class _Resp:
            def json(self):
                return payload

        return _Resp()


def _login(monkeypatch):
    """Drive the real callback with a fat token; return a signed-in client."""
    monkeypatch.setattr(
        satellite_planner.oauth, "keycloak", _FakeKeycloak(FAT_TOKEN, USERINFO), raising=False
    )
    monkeypatch.setattr(satellite_planner, "_dev_auth_bypass_active", lambda: False)
    client = APP.test_client()
    response = client.get("/callback")
    assert response.status_code in (301, 302), "callback should have signed us in"
    return client


def _header_bytes(response) -> int:
    """Total wire size of the response headers, as nginx buffers them."""
    return sum(len(k) + len(str(v)) + 4 for k, v in response.headers.items())


def test_the_oidc_token_is_not_persisted_in_the_session(monkeypatch):
    """Nothing reads it back, and it is the bulk of the cookie."""
    client = _login(monkeypatch)

    with client.session_transaction() as sess:
        assert "token" not in sess, (
            "the OIDC token is back in the session; it is serialised into "
            "Set-Cookie on every response and nothing ever reads it"
        )
        assert sess.get("user", {}).get("sub") == "id-token-subject"


def test_the_session_cookie_leaves_room_for_a_long_redirect(monkeypatch):
    """Cookie plus Location must fit a stock nginx buffer, with headroom."""
    client = _login(monkeypatch)

    response = client.get("/health")
    cookie = response.headers.get("Set-Cookie", "")
    assert cookie, "a permanent session should refresh its cookie on each response"

    budget = NGINX_DEFAULT_BUFFER - len(COVERAGE_QUERY)
    assert len(cookie) < budget, (
        f"Set-Cookie is {len(cookie)} bytes; a coverage redirect needs "
        f"{len(COVERAGE_QUERY)} for Location, leaving {budget} inside a "
        f"{NGINX_DEFAULT_BUFFER}-byte nginx buffer. This is the 10 Aug 502."
    )


def test_the_coverage_redirect_fits_in_a_stock_nginx_buffer(monkeypatch):
    """The failing request itself: /globe -> /globe_loading with the cookie."""
    client = _login(monkeypatch)

    response = client.get(f"/globe?{COVERAGE_QUERY}", follow_redirects=False)

    assert response.status_code in (301, 302), (
        f"expected the loading redirect, got {response.status_code}"
    )
    assert "/globe_loading" in (response.headers.get("Location") or "")

    total = _header_bytes(response)
    assert total < NGINX_DEFAULT_BUFFER, (
        f"response headers total {total} bytes, over the {NGINX_DEFAULT_BUFFER}-byte "
        f"stock nginx buffer. nginx answers 'upstream sent too big header' and "
        f"the browser sees 502. Location is "
        f"{len(response.headers.get('Location') or '')} bytes, Set-Cookie is "
        f"{len(response.headers.get('Set-Cookie') or '')}."
    )
