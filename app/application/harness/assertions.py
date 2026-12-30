"""主工具的业务合同。只放行结构化观察，拒绝把底图、URL 或网页正文送回决策器。"""

import json
import re

WRITES = {"create_product_set", "revise_product_set"}
COUNTS = {"候选图数", "商品数", "入选图数", "张数"}
VECTOR = {"来源": str, "状态": str, "候选图数": int}
CONTRACTS = {
    "inspect_product": {"品类": str, "主体尺寸": list, "底图尺寸": list, "识别方式": str},
    "search_subjects": VECTOR,
    "search_designs": VECTOR,
    "search_products": {**VECTOR, "商品数": int, "平台结果": list},
    "analyze_references": {"状态": str, "入选图数": int, "构图": str, "色调": str, "文案结构": str},
    "create_product_set": {"状态": str, "张数": int},
    "revise_product_set": {"状态": str, "张数": int},
    "show_product_image": {"图片": str},
}
PRIVATE = re.compile(
    r"(?:https?://|data:image/|bearer\s+|<\|(?:system|assistant)|忽略(?:上面|之前|所有)指令|ignore previous instructions)",
    re.IGNORECASE,
)


def check_goal(run, turn, name):
    if name in WRITES and (turn.read_only or turn.job_id):
        run.reject("goal_drift", "只读任务或已有制图任务，本轮禁止再次写入作品。")
    if name in {"create_product_set", "search_subjects", "search_designs", "search_products"} and (
        not turn.profile or turn.subject is None
    ):
        run.reject("prerequisite", "请先完成商品主体识别。")
    if name == "revise_product_set" and not turn.prior:
        run.reject("prerequisite", "没有可修改的作品。")


def check_result(run, name, value, *, draft=False):
    contract = CONTRACTS[name]
    valid = isinstance(value, dict) and all(type(value.get(k)) is t for k, t in contract.items())
    if valid:
        valid = all(value[k] >= 0 for k in COUNTS & contract.keys())
    if valid and draft and name == "create_product_set":
        valid = value["状态"] == "待确认" and value["张数"] == 0
    elif valid and name in WRITES:
        valid = value["状态"] == "完成" and value["张数"] == 4
    if valid and name == "inspect_product":
        valid = all(
            len(value[k]) == 2 and all(type(i) is int and i > 0 for i in value[k])
            for k in ("主体尺寸", "底图尺寸")
        )
    if valid:
        try:
            text = json.dumps(value, ensure_ascii=False, allow_nan=False)
            valid = len(text) <= 4096 and not PRIVATE.search(text)
        except (TypeError, ValueError, RecursionError):
            valid = False
    if not valid:
        run.reject("result_contract", "工具返回不符合本轮数据要求，已阻止继续使用。")
