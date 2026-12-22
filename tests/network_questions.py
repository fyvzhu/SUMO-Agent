"""Live network scenarios requested on Dec 22. All follow-ups enter through Edge."""
import shutil

CASES = [
    ("simplified", "帮我生成一个3×3的网格简化路网，相邻路口间距100米，每条道路1条车道。"),
    ("bbox", "下载 bbox=[116.4,39.9,116.5,40.0]真实路网"),
    ("place_area", "下载“广州大学城”真实路网。"),
    ("place_area", "下载“广州天河区”真实路网。"),
    ("bbox", "按西南角116.399、39.899和东北角116.402、39.902下载真实路网。"),
    ("coordinate_radius", "按中心点经度116.4005、纬度39.9005、半径1500米下载真实路网。"),
    ("coordinate_radius", "按中心点经度116.4005、纬度39.9005、半径-1500米下载真实路网。"),
    ("polygon", "我想按多边形范围下载真实路网，请告诉我需要上传什么文件。"),
]


async def branches(case, out):
    files = out / "inputs"
    files.mkdir(exist_ok=True)
    for name in ("od.csv", "boundary.geojson"):
        shutil.copyfile(out.parent / "gen" / "inputs" / name, files / name)
    return {f"q{i}-{op}": (text, "", ()) for i, (op, text) in enumerate(CASES, 1)}, files


def matches(i, task):
    p = task.get("slots", {})
    if task.get("op") != CASES[i-1][0] or task.get("output") != "default":
        return False
    if i == 1:
        return (p.get("nx"), p.get("ny"), p.get("road_length_m"), p.get("lanes")) == (3, 3, 100, 1)
    if i in (2, 5):
        return p.get("bbox") == ([116.4, 39.9, 116.5, 40.0] if i == 2 else [116.399, 39.899, 116.402, 39.902])
    if i in (3, 4):
        location = p.get("_resolved_place", {}).get("display_name", p.get("location", ""))
        return ("大学城" if i == 3 else "天河") in location and "广州" in location
    if i in (6, 7):
        return (p.get("center_lon"), p.get("center_lat"), p.get("radius_km")) == (116.4005, 39.9005, 1.5)
    return p.get("_upload_descriptor", {}).get("name") == "boundary.geojson" and p.get("bbox") == [116.399, 39.899, 116.405, 39.905]


async def converse(i, turn, rec, files, limiter):
    op, question = CASES[i-1]
    task = await turn(question)
    if i == 8:
        task = await turn("这是我的文件。", [files / "od.csv"])
        task = await turn("我重新上传了文件，请用这份。", [files / "boundary.geojson"])
    if i == 7:
        # Keep the original coordinates implicit to test memory after the correction.
        if task.get("slot") == "output_mode" and "半径" not in rec["turns"][-1]["replyUI"]:
            task = await turn("默认目录。")
        rec["corrected_at"] = len(rec["turns"])+1
        task = await turn("半径改成1500米。")
    if i in (3, 4) and task.get("slot")=="area_mode":
        task = await turn("按地名下载。")
    for attempt in range(6):
        if task.get("status") == "waiting_approval" and matches(i, task):
            async with limiter:
                await turn("确认")
            return
        if not task.get("output") or task.get("slot") == "output_mode":
            if not any(t["input"] == "使用默认目录。" for t in rec["turns"]):
                task = await turn("使用默认目录。")
                continue
        request = {
            3: "地名是广州大学城。",
            4: "按地名下载广东省广州市天河区真实路网。",
            7: question.replace("-1500", "1500"),
            8: "按我上传的 boundary.geojson 多边形范围下载真实路网。",
        }.get(i, question)
        if i in (3, 4) and task.get("status")=="waiting_user":
            if "确认" in rec["turns"][-1]["replyUI"][-50:]:
                async with limiter:
                    task = await turn("确认")
                if "job" in rec["turns"][-1]:
                    return
                continue
            if i == 4:
                request = "地名是广州市天河区。" if attempt < 3 else "请按地名解析 Tianhe District, Guangzhou, China（广州市天河区）。"
        if attempt >= 5:
            break
        task = await turn(request + "使用默认目录。")
