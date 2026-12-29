"""Export matched E1 tasks and independently grade external AgentSUMO artifacts."""

import argparse
from hashlib import sha256
from pathlib import Path
import shutil
from loguru import logger
from pydantic import Field

from experiments.common.schema import Strict, attachment, Case
from experiments.common.runner import run_path, write_json
from experiments.common.evaluation import read, score, verify_files, write


class ExternalRun(Strict):
    model: str = Field(min_length=1)
    version: str = Field(min_length=1)
    seconds: float = Field(gt=0, allow_inf_nan=False)
    completed: bool


def compare(root, export):
    manifest = read(root / "manifest.json")
    cases = {c["id"]: Case.model_validate(c) for c in read(root / "cases.json") if "shared" in c["tags"]}
    results = []
    for cid, v, r, p in manifest["plan"]:
        if v != "full" or cid not in cases:
            continue
        case = cases[cid]
        local = root / "raw" / f"{cid}-{v}-{r}-{p}.json"
        if not local.exists():
            raise ValueError(f"本地对照尚未完成 {cid}")
        bundle = root / "agentsumo" / f"{cid}-{r}"
        files = [attachment(root.parent.parent, f) for f in case.input.files]
        request = dict(
            text=case.input.text, files={f.name: sha256(f.read_bytes()).hexdigest() for f in files}
        )
        if export:
            (bundle / "output").mkdir(parents=True)
            write_json(bundle / "request.json", request)
            for f in files:
                shutil.copyfile(f, bundle / f.name)
            continue
        if read(bundle / "request.json") != request or any(
            sha256((bundle / f.name).read_bytes()).hexdigest() != request["files"][f.name] for f in files
        ):
            raise ValueError("外部对照输入变化")
        run = ExternalRun.model_validate(read(bundle / "run.json"))
        ours = score(root, read(local), case)
        output = bundle / "output"
        valid = False
        if run.completed:
            nets = list(output.glob("*.net.xml"))
            if len(nets) != 1 or not nets[0].resolve().is_relative_to(output.resolve()):
                raise ValueError("外部任务必须提供唯一最终路网文件")
            valid = verify_files(output, case.expected)
        results.append(
            dict(
                case_id=cid,
                repeat=r,
                local_model=manifest["model"],
                local_status=ours["status"],
                local_time_s=ours["time_s"],
                external_model=run.model,
                external_version=run.version,
                external_passed=valid,
                external_time_s=run.seconds,
            )
        )
    if not cases or not any(c in cases and v == "full" for c, v, *_ in manifest["plan"]):
        raise ValueError("请选择带 shared 标签、包含 full 的 E1 批次")
    if export:
        logger.info("独立对照输入已导出 {}", root / "agentsumo")
    else:
        write(root / "tables" / "agentsumo.csv", results)
        logger.info("已独立核验 {} 份外部结果", len(results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["export", "evaluate"])
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    compare(
        run_path(Path(__file__).resolve().parents[1] / "ex01_task_execution", args.run_id),
        args.action == "export",
    )
