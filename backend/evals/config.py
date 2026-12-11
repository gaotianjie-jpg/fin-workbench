"""评测用到的路由和候选模型。路由名是网关配置（infra/litellm/config.yaml）里左边那个名字。"""

MAIN_ROUTE = "buyback"
SECOND_ROUTE = "buyback-deepseek"
# 选型的候选：路由加上开不开思考。开不开思考是调用时的参数，不是网关里的另一条路由，
# 所以"qwen3.7-plus 关思考"和"开思考"是同一条路由的两个候选。
CANDIDATES = (
    {"key": "qwen-plus", "route": "qwen-plus", "thinking": False, "label": "qwen3.7-plus（关思考）",
     "family": "千问", "silver_author": True},
    {"key": "qwen-plus-thinking", "route": "qwen-plus", "thinking": True, "label": "qwen3.7-plus（开思考）",
     "family": "千问", "silver_author": True},
    {"key": "qwen-max", "route": "qwen-max", "thinking": False, "label": "qwen3.8-max", "family": "千问",
     "silver_author": False},
    {"key": "qwen-flash", "route": "qwen-flash", "thinking": False, "label": "qwen3.8-flash",
     "family": "千问", "silver_author": False},
    {"key": "deepseek-pro", "route": "deepseek-pro", "thinking": False, "label": "deepseek-v4-pro",
     "family": "DeepSeek", "silver_author": True},
    {"key": "deepseek-flash", "route": "deepseek-flash", "thinking": False, "label": "deepseek-v4.1-flash",
     "family": "DeepSeek", "silver_author": False},
)
CANDIDATE = {item["key"]: item for item in CANDIDATES}
ROUTES = (MAIN_ROUTE, SECOND_ROUTE, "qwen-plus", "qwen-max", "qwen-flash", "deepseek-pro",
          "deepseek-flash")
ROUTE_LABELS = {
    "buyback": "buyback（主力）", "buyback-deepseek": "buyback-deepseek（第二家）",
    "qwen-plus": "qwen-plus（qwen3.7-plus）", "qwen-max": "qwen-max（qwen3.8-max）",
    "qwen-flash": "qwen-flash（qwen3.8-flash）", "deepseek-pro": "deepseek-pro（deepseek-v4-pro）",
    "deepseek-flash": "deepseek-flash（deepseek-v4.1-flash）",
}


def family(route):
    """路由背后是哪一家。评委要和被评的不是一家。"""
    return "DeepSeek" if "deepseek" in route else "千问"


def check_route(route):
    if route not in ROUTES:
        raise ValueError(f"不认识的路由 {route}，可选 {'、'.join(ROUTES)}")
    return route
