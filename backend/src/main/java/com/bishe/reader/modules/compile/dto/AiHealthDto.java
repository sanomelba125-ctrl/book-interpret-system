package com.bishe.reader.modules.compile.dto;

import com.fasterxml.jackson.annotation.JsonAlias;
import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** 脱敏后的 AI 引擎健康状态（对内兼容 Python snake_case，对外严格输出 camelCase；严禁透传任何密钥或连接串）。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
@JsonIgnoreProperties(ignoreUnknown = true)
public class AiHealthDto {
    private String status;

    @JsonAlias("db_dialect")
    private String dbDialect;

    @JsonAlias("db_ok")
    private boolean dbOk;

    @JsonAlias("llm_configured")
    private boolean llmConfigured;

    @JsonAlias("llm_gen_model")
    private String llmGenModel;

    @JsonAlias("llm_eval_model")
    private String llmEvalModel;

    @JsonAlias("embedding_provider")
    private String embeddingProvider;

    @JsonAlias("active_jobs")
    private int activeJobs;
}
