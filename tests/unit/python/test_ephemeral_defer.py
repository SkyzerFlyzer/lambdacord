from pathlib import Path

import pytest


def check_ingress_wiring(main_tf):
    assert "DISCORD_EPHEMERAL_DEFER_ROUTES" in main_tf
    assert "local.discord_ephemeral_defer_routes" in main_tf


def test_root_main_tf_wires_generated_local_into_ingress_env():
    main_tf = (Path(__file__).resolve().parents[3] / "infra/terraform/main.tf").read_text(encoding="utf-8")
    check_ingress_wiring(main_tf)
    with pytest.raises(AssertionError):
        check_ingress_wiring(main_tf.replace("DISCORD_EPHEMERAL_DEFER_ROUTES", "BROKEN"))
