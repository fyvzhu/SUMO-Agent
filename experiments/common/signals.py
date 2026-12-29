"""Cross-check the remote run against individual trip rows and sampled queues."""

import csv
from hashlib import sha256
import json
from math import isclose
from statistics import mean
from xml.etree import ElementTree as ET


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def signal(directory, p):
    data = json.loads((directory / "experiment.json").read_text(encoding="utf8"))
    strategies = p["strategies"]
    ok = (
        data["seeds"] == [42]
        and data["replay_seed"] == 42
        and all(data[k] == p[k] for k in ("begin", "end", "baseline", "primary"))
        and sorted(strategies)
        == sorted(data["strategies"])
        == sorted(r["strategy"] for r in data["runs"])
        == sorted(r["strategy"] for r in data["summary"])
    )
    for name, field in [("network.net.xml", "source_sha256"), ("traffic.rou.xml", "demand_sha256")]:
        digest = sha256((directory / name).read_bytes()).hexdigest()
        ok &= digest == data[field] and digest == p.get(field, digest)
    for name in ["signal_control_metrics.png", "report.pdf", "report.md"]:
        ok &= (directory / name).stat().st_size > 0
    ok &= data["analysis"]["status"] == "ready"
    metrics = []
    history = []
    for run in data["runs"]:
        name = run["strategy"]
        summary = next(s for s in data["summary"] if s["strategy"] == name)
        stem = "signal_" + name
        trip = rows(directory / (stem + "_trip.csv"))
        traffic = rows(directory / (stem + "_traffic.csv"))
        samples = [float(r["AQL"]) for r in traffic if r["AQL"]]
        duration = p["end"] - p["begin"]
        arrived = 0
        for r in traffic:
            arrived += int(r["number_arrived_car"])
            if r["AQL"]:
                history.append(
                    dict(strategy=name, time_s=float(r["time_sec"]), aql=float(r["AQL"]), arrived=arrived)
                )
        stats = dict(
            att=mean(float(r["duration_sec"]) for r in trip),
            awt=mean(float(r["wait_sec"]) for r in trip),
            aql=mean(samples),
            completion=len(trip) / duration,
            completed_vehicles=len(trip),
        )
        ok &= (
            run["seed"] == 42
            and arrived == len(trip) == len({r["id"] for r in trip})
            and len(traffic) == duration
            and run["simulation_seconds"] == duration
            and all(isclose(stats[k], row[k], abs_tol=1e-5) for row in (run, summary) for k in stats)
        )
        tls = stem + ".tls.add.xml"
        cfg = ET.parse(directory / (stem + ".sumocfg"))
        ok &= tls in cfg.find(".//additional-files").get("value").split(",")
        ok &= bool(ET.parse(directory / tls).findall("tlLogic"))
        metrics.append(
            dict(
                strategy=name,
                seed=run["seed"],
                rank=summary["rank"],
                **stats,
                seconds=data["timing"]["algorithm_seconds"][name]
            )
        )
    key = p["primary"]
    best = (max if key == "completion" else min)(r[key] for r in metrics)
    ok &= all(isclose(r[key], best) == (r["rank"] == 1) for r in metrics)
    return ok, metrics, history
