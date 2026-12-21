package com.bishe.reader.modules.compile.dto;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** 纯统计聚合：基于 MySQL 存量 token_usage_json 汇总（零 AI 推理）。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class TelemetrySummaryDto {
    private int totalLlmCalls;
    private int fallbackCalls;
    private double fallbackRate;
    private long promptTokens;
    private long cacheHitTokens;
    private long completionTokens;
    private long totalTokens;
    private double estimatedCostCny;
    private int degradedChapters;
    private long totalElapsedMs;
}
