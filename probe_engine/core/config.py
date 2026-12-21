# -*- coding: utf-8 -*-
"""探针工程配置与 Token 成本估算。"""
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
DOCKER_ENV_FILE = BASE_DIR / ".env.docker"
DEFAULT_SQLITE_URL = f"sqlite:///{(BASE_DIR / 'data' / 'probe.db').as_posix()}"

# 每百万 Token 参考单价（人民币元）：(输入未命中, 输入缓存命中, 输出)
# 注：商汤免费 TokenPlan 在体验额度内实际按 0 元计费，此处保留官方/参考估算单价供论文成本对照。
MODEL_PRICING_CNY_PER_M: dict[str, tuple[float, float, float]] = {
    "deepseek-flash": (0.5, 0.05, 2.0),
    "deepseek-chat": (2.0, 0.2, 8.0),
    "deepseek-reasoner": (4.0, 1.0, 16.0),
    "sensenova-6.8-flash": (0.5, 0.05, 2.0),
    "sensenova-6.8-flash-lite": (0.2, 0.02, 0.8),
    "glm-5.3": (1.0, 0.1, 4.0),
    "kimi-k3": (1.0, 0.1, 4.0),
}


class ProbeSettings(BaseSettings):
    """从 .env 读取探针阶段运行时配置。"""

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = DEFAULT_SQLITE_URL

    llm_api_key: str = ""
    llm_base_url: str = "https://token.sensenova.cn/v1"
    llm_strong_model: str = "deepseek-flash"
    llm_gen_model: str = "deepseek-flash"
    llm_eval_model: str = "deepseek-flash"

    # 商汤 SenseNova 思考与高容错连接配置
    llm_reasoning_effort: str = "max"
    llm_keyfacts_reasoning_effort: str = "low"
    llm_gcemb_reasoning_effort: str = "low"
    llm_gen_reasoning_effort: str = "medium"
    llm_eval_reasoning_effort: str = "high"
    llm_rewrite_reasoning_effort: str = "medium"
    llm_claim_reasoning_effort: str = "low"
    llm_critic_reasoning_effort: str = "high"
    llm_max_tokens: int = 16384
    llm_use_stream: bool = True
    llm_connect_timeout_sec: float = 15.0
    llm_read_timeout_sec: float = 90.0
    llm_max_stream_sec: float = 120.0
    llm_max_retries: int = 3
    llm_min_interval_sec: float = 1.5
    llm_fallback_models: str = "sensenova-6.8-flash,sensenova-6.8-flash-lite"

    embedding_provider: str = "local_hash"
    embedding_api_key: str = ""
    embedding_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_model: str = "BAAI/bge-m3"

    parser_version: str = "parse-v1"
    gen_prompt_version: str = "gen-v1"
    eval_prompt_version: str = "eval-v1"
    agg_prompt_version: str = "agg-v1"

    eval_faithfulness_threshold: float = 0.85
    eval_completeness_threshold: float = 0.80
    max_rewrite_rounds: int = 2

    # 第二轨外部批判核验（Wikipedia / OpenAlex / Crossref）配置
    critic_search_sources: str = "wikipedia,openalex"
    critic_max_claims_per_chapter: int = 4
    critic_max_evidences_per_claim: int = 4
    critic_min_relevance_score: float = 0.18
    critic_http_timeout_sec: float = 12.0
    critic_http_user_agent: str = "BisheBookProbe/0.3 (academic graduation design; local-probe)"
    openalex_api_key: str = ""

    # FastAPI 服务化与 MySQL 集成配置
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    internal_api_token: str = ""
    allow_insecure_no_token: bool = False
    upload_dir: str = str((BASE_DIR.parent / "storage" / "uploads").resolve())
    java_callback_base_url: str = "http://127.0.0.1:8080"
    mysql_test_url: str = ""

    def parsed_fallback_models(self) -> list[str]:
        return [m.strip() for m in self.llm_fallback_models.split(",") if m.strip()]

    def parsed_search_sources(self) -> list[str]:
        """解析并去重外部检索源列表，保留配置顺序；为空时回退默认双源。"""
        seen: set[str] = set()
        sources: list[str] = []
        for raw in self.critic_search_sources.split(","):
            item = raw.strip().lower()
            if item and item not in seen:
                seen.add(item)
                sources.append(item)
        return sources or ["wikipedia", "openalex"]

    def resolve_reasoning_effort(self, stage: str) -> str:
        """按阶段解析思考深度配置，未命中或配置为空白时回退全局 llm_reasoning_effort。"""
        key = (stage or "").strip().lower()
        mapping = {
            "keyfacts": self.llm_keyfacts_reasoning_effort,
            "gcemb": self.llm_gcemb_reasoning_effort,
            "gen": self.llm_gen_reasoning_effort,
            "generate": self.llm_gen_reasoning_effort,
            "eval": self.llm_eval_reasoning_effort,
            "track1_eval": self.llm_eval_reasoning_effort,
            "rewrite": self.llm_rewrite_reasoning_effort,
            "targeted_rewrite": self.llm_rewrite_reasoning_effort,
            "claim": self.llm_claim_reasoning_effort,
            "claims": self.llm_claim_reasoning_effort,
            "claim_extract": self.llm_claim_reasoning_effort,
            "critic": self.llm_critic_reasoning_effort,
            "critic_verify": self.llm_critic_reasoning_effort,
            "track2_verdict": self.llm_critic_reasoning_effort,
            "agg": self.llm_critic_reasoning_effort,
        }
        val = (mapping.get(key) or "").strip()
        return val if val else self.llm_reasoning_effort


class ServiceSettings(ProbeSettings):
    """FastAPI 服务与 MySQL 集成配置：叠加读取可选 .env.docker，不污染 Phase-1 默认 ProbeSettings。"""

    model_config = SettingsConfigDict(
        env_file=(BASE_DIR / ".env", DOCKER_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )


def get_settings() -> ProbeSettings:
    """获取当前配置实例（仅读取 .env 与系统环境变量，保持 Phase-1 脚本兼容）。"""
    return ProbeSettings()


def get_service_settings() -> ProbeSettings:
    """获取 FastAPI 服务与集成测试配置（按 .env -> .env.docker -> 系统环境变量 优先级叠加）。"""
    return ServiceSettings()


def estimate_token_cost_cny(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    cache_hit_tokens: int = 0,
) -> float:
    """按模型单价估算单次或累计调用费用（人民币元）。"""
    miss_price, hit_price, out_price = MODEL_PRICING_CNY_PER_M.get(
        model, MODEL_PRICING_CNY_PER_M["deepseek-chat"]
    )
    uncached = max(0, prompt_tokens - cache_hit_tokens)
    cost = (
        uncached * miss_price + cache_hit_tokens * hit_price + completion_tokens * out_price
    ) / 1_000_000.0
    return round(cost, 6)
