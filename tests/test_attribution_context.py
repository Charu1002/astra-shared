import satellite_planner as sp


def test_attribution_context_normal_simulation_shows_only_cesium_flags():
    context = sp._build_attribution_context({"clutter_enable": False}, "synthetic")

    assert context == {
        "show_cesium_credit": True,
        "clutter_enabled": False,
        "live_data_enabled": False,
        "orbital_provider": None,
    }


def test_attribution_context_clutter_enabled_without_live_data():
    context = sp._build_attribution_context({"clutter_enable": True}, "synthetic")

    assert context["clutter_enabled"] is True
    assert context["live_data_enabled"] is False
    assert context["orbital_provider"] is None


def test_attribution_context_live_celestrak_provider():
    context = sp._build_attribution_context({"tle_source": "celestrak"}, "live")

    assert context["live_data_enabled"] is True
    assert context["orbital_provider"] == "celestrak"


def test_attribution_context_live_n2yo_provider_with_clutter():
    context = sp._build_attribution_context({"tle_source": "n2yo", "clutter_mode": "enable"}, "live")

    assert context["clutter_enabled"] is True
    assert context["live_data_enabled"] is True
    assert context["orbital_provider"] == "n2yo"


def test_attribution_context_synthetic_ignores_provider_value():
    context = sp._build_attribution_context({"tle_source": "celestrak"}, "synthetic")

    assert context["live_data_enabled"] is False
    assert context["orbital_provider"] is None


def test_attribution_context_geo_live_celestrak_counts_as_live_data():
    context = sp._build_attribution_context({"tle_source": "celestrak"}, "geo")

    assert context["live_data_enabled"] is True
    assert context["orbital_provider"] == "celestrak"


def test_attribution_context_geo_manual_has_no_orbital_provider():
    context = sp._build_attribution_context({"clutter_enable": False}, "geo")

    assert context["live_data_enabled"] is False
    assert context["orbital_provider"] is None
