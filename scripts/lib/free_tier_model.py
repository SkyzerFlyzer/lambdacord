#!/usr/bin/env python3
"""Model free-tier usage across the framework and installed modules."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

MONTH_MIN = 30 * 24 * 60  # 43,200 one-minute ticks per 30-day month

LIMITS = {
    "lambda_requests": 1_000_000,
    "lambda_gb_s": 400_000,
    "sqs_requests": 1_000_000,
    "kms_requests": 20_000,
    "logs_gb": 5.0,           # ingestion + archive storage + Insights scanned share one 5 GB pool
    "dynamodb_rcu": 25,       # provisioned only; account-wide per Region incl. GSIs
    "dynamodb_wcu": 25,
}

# ---------------------------------------------------------------- assumptions
@dataclass
class Assumptions:
    services_per_guild: int = 3          # S: ARK maps per guild
    accounts_per_guild: int = 1          # A: linked Nitrado accounts
    interactions_per_month: int = 3_000  # slash/component/modal (3 Lambda invocations each)
    autocomplete_keystrokes: int = 6_000  # each = 3 sync invocations
    worker_seconds: float = 1.0          # billed duration of a poller worker run
    dispatcher_noop_seconds: float = 0.05
    interaction_worker_seconds: float = 0.8
    init_seconds: float = 0.15           # INIT is billed for every cold start
    poller_cold_starts_per_fn_day: int = 12   # env recycling for per-minute functions (AWS does not publish this)
    interactive_cold_ratio: float = 0.5
    secrets_per_poller_cold_start: float = 1.0
    secrets_per_interactive_cold_start: float = 1.0
    sqs_idle_pollers_per_esm: int = 5    # 1..5; AWS starts 5 and cannot drop to 2 when maximum_concurrency is set
    log_bytes_per_invocation: int = 700  # START/END/REPORT (~350 B) + app lines
    poller_max_concurrent: int = 1       # guilds each game's dispatcher admits per tick


@dataclass
class Scenario:
    name: str
    asa_guilds: int
    ase_guilds: int
    asa_relay_services: int = 0  # ASA services with the RCON chat relay enabled
    skus_configured: bool = True  # False => no eligible guild workers
    polling_enabled: bool = True  # Terraform defaults to False


@dataclass
class Result:
    rows: dict = field(default_factory=dict)

    def add(self, key, value, note=""):
        self.rows[key] = (value, note)


def ark_current(a: Assumptions, s: Scenario) -> Result:
    """Model the per-kind dispatcher scenario."""
    r = Result()
    dispatch = 109_440 + 139_680  # ASA 4 rules + ASE 5 rules, every tick regardless of guilds
    asa_worker = 43_200 + 43_200 + 21_600 + 1_440  # tribelog + chat-relay + status + modwatch (restart only when pending)
    ase_worker = 43_200 + 8_640 + 1_440            # tribelog + status + modwatch
    workers = (s.asa_guilds * asa_worker + s.ase_guilds * ase_worker) if s.skus_configured else 0
    inter = 3 * (a.interactions_per_month + a.autocomplete_keystrokes)
    req = dispatch + workers + inter
    gb_s = (dispatch * 0.25 * a.dispatcher_noop_seconds
            + workers * 0.25 * a.worker_seconds
            + a.interactions_per_month * (0.5 * 0.05 + 0.25 * 0.05 + 0.25 * a.interaction_worker_seconds)
            + a.autocomplete_keystrokes * (0.5 * 0.05 + 0.25 * 0.05 + 0.25 * 0.3))
    poller_fns = 11
    cold_poller = poller_fns * a.poller_cold_starts_per_fn_day * 30
    cold_inter = (a.interactions_per_month + a.autocomplete_keystrokes) * a.interactive_cold_ratio
    gb_s += (cold_poller + cold_inter) * 0.25 * a.init_seconds
    idle_sqs = 9 * a.sqs_idle_pollers_per_esm * 3 * MONTH_MIN  # 20 s long polls
    sqs = idle_sqs + 3 * workers  # send + receive + delete per message
    kms = cold_poller * a.secrets_per_poller_cold_start + cold_inter * a.secrets_per_interactive_cold_start
    logs = (req * a.log_bytes_per_invocation) / 1e9 * 2  # ingest + ~1 month stored at 30-day retention
    # DynamoDB: on-demand => every request billed; report average provisioned-equivalent need anyway
    S, A = a.services_per_guild, a.accounts_per_guild
    rcu_per_tick = 3 + (2 + A + 1 + S) + 1.5 * S     # overhead + services() + per-service cursor/breaker
    wcu_per_tick = 3 + S
    asa_rcu = (rcu_per_tick * (1 + 0.5) + 2) / 60     # tribelog/min + status/2min + dispatcher query
    asa_wcu = (wcu_per_tick * 1.5) / 60
    ase_rcu = asa_rcu * 1.8
    ase_wcu = asa_wcu * 1.8
    rcon_wcu = s.asa_relay_services * 22 / 60  # TOTAL relay services: relay cursor ~22 KB per minute
    rcu = (s.asa_guilds * asa_rcu + s.ase_guilds * ase_rcu) if s.skus_configured else 0
    wcu = (s.asa_guilds * asa_wcu + s.ase_guilds * ase_wcu + rcon_wcu) if s.skus_configured else 0
    r.add("lambda_requests", req)
    r.add("lambda_gb_s", gb_s)
    r.add("sqs_requests", sqs, f"{idle_sqs:,} of it is idle ESM polling")
    r.add("kms_requests", kms, "estimate: depends on undocumented env recycling")
    r.add("logs_gb", logs)
    r.add("dynamodb_billing", "PAY_PER_REQUEST", "on-demand has NO free tier: every request is billed")
    r.add("dynamodb_avg_rcu_need", rcu)
    r.add("dynamodb_avg_wcu_need", wcu)
    r.add("reserved_concurrency", 220, "account limit is 10 -> apply fails (needs >=100 unreserved)")
    return r


def ark_target(a: Assumptions, s: Scenario) -> Result:
    """Model the consolidated direct-dispatch scenario."""
    r = Result()
    polling_on = s.polling_enabled
    dispatch = 2 * MONTH_MIN if polling_on else 0
    # Status is due every tick, so each game's dispatcher admits its concurrency cap every minute.
    admitted = min(s.asa_guilds, a.poller_max_concurrent) + min(s.ase_guilds, a.poller_max_concurrent)
    workers = admitted * MONTH_MIN if polling_on and s.skus_configured else 0
    inter = 3 * (a.interactions_per_month + a.autocomplete_keystrokes)
    req = dispatch + workers + inter
    gb_s = (dispatch * 0.25 * 0.1 + workers * 0.25 * a.worker_seconds
            + a.interactions_per_month * (0.5 * 0.05 + 0.25 * 0.05 + 0.25 * a.interaction_worker_seconds)
            + a.autocomplete_keystrokes * (0.5 * 0.05 + 0.25 * 0.05 + 0.25 * 0.3))
    poller_fns = 4 if polling_on else 0
    cold_poller = poller_fns * a.poller_cold_starts_per_fn_day * 30
    cold_inter = (a.interactions_per_month + a.autocomplete_keystrokes) * a.interactive_cold_ratio
    gb_s += (cold_poller + cold_inter) * 0.25 * a.init_seconds
    kms = cold_poller * a.secrets_per_poller_cold_start + cold_inter * a.secrets_per_interactive_cold_start
    logs = (req * a.log_bytes_per_invocation) / 1e9 * 2
    S, A = a.services_per_guild, a.accounts_per_guild
    rcu_tick = 3 + (2 + A) + 2.5 * S  # live discovery plus per-service cursor, breaker and marker reads
    rcu_tick += S  # strongly consistent leaderboard read per map, assuming every read of the log scores
    wcu_tick = 4 + S + 4 * S  # cursors, breakers and one leaderboard item of up to 4 KB per map
    rcon_wcu = s.asa_relay_services * 2 * 0.5 / 60  # compact relay cursor <= 2 KB, every 2 min
    r.add("lambda_requests", req)
    r.add("lambda_gb_s", gb_s)
    r.add("sqs_requests", 0, "no event-source mappings")
    r.add("kms_requests", kms)
    r.add("logs_gb", logs)
    r.add("dynamodb_billing", "PROVISIONED 16/16", "within 25/25 account budget")
    r.add("dynamodb_avg_rcu_need", (admitted * rcu_tick + s.asa_guilds + s.ase_guilds) / 60 if workers else 0)
    r.add("dynamodb_avg_wcu_need", (admitted * wcu_tick / 60 + rcon_wcu) if workers else 0)
    r.add("reserved_concurrency", 0, "fan-out capped in dispatcher (<= 3 concurrent)")
    return r


def verdict(key, value):
    if key in LIMITS and isinstance(value, (int, float)):
        lim = LIMITS[key]
        pct = 100 * value / lim
        return f"{pct:6.1f}% of {lim:,}", ("FAIL" if value > lim else ("WARN" if pct > 70 else "ok"))
    if key == "dynamodb_billing":
        return "", ("FAIL" if "PAY_PER_REQUEST" in str(value) else "ok")
    if key == "reserved_concurrency":
        return "", ("FAIL" if value else "ok")
    if key in ("dynamodb_avg_rcu_need", "dynamodb_avg_wcu_need"):
        cap = 10  # ASA 9 + ASE 1 of the in-scope 16/16 provisioned budget
        return f"vs ~{cap} ARK share", ("FAIL" if value > cap else ("WARN" if value > 0.7 * cap else "ok"))
    return "", ""


SCENARIOS = [
    Scenario("idle, SKUs unset (Terraform default)", 0, 0, skus_configured=False, polling_enabled=False),
    Scenario("idle, SKUs configured, 0 guilds", 0, 0),
    Scenario("small: 3 ASA + 2 ASE guilds", 3, 2, asa_relay_services=2),
    Scenario("medium: 8 ASA + 6 ASE guilds", 8, 6, asa_relay_services=6),
]


def main() -> None:
    a = Assumptions()
    for model in (ark_current, ark_target):
        print(f"\n=== {model.__name__}: {model.__doc__.splitlines()[0]}")
        for s in SCENARIOS:
            res = model(a, s)
            print(f"\n-- {s.name}")
            for key, (value, note) in res.rows.items():
                pct, flag = verdict(key, value)
                v = f"{value:,.1f}" if isinstance(value, float) else (f"{value:,}" if isinstance(value, int) else value)
                print(f"   {flag:4} {key:24} {v:>22} {pct:22} {note}")
    # guild ceilings (requests are the binding Lambda limit)
    print("\n=== guild-game ceilings (Lambda 1M requests, 300k reserved for interactions/headroom)")
    for label, per in (("current ASA", 66_240), ("current ASE", 96_480)):
        print(f"   {label:12} ~{math.floor((700_000 - 249_120) / per)} guilds")
    print(f"   target any   requests stay {2 * MONTH_MIN * (1 + a.poller_max_concurrent):,}; each guild is polled every"
          f" <guilds per game> / {a.poller_max_concurrent} minutes")


if __name__ == "__main__":
    main()
