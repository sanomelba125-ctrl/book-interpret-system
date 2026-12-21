package com.bishe.reader.modules.compile.service;

import com.bishe.reader.common.util.JsonColumns;
import com.bishe.reader.modules.compile.dto.TelemetrySummaryDto;
import com.bishe.reader.modules.compile.entity.ChapterCompileTaskEntity;
import com.fasterxml.jackson.databind.JsonNode;
import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.List;

/** 纯 Java 遥测汇总工具：解析 chapter_compile_tasks.token_usage_json（不含任何模型定价或 AI 逻辑）。 */
public final class TokenTelemetryAggregator {

    private TokenTelemetryAggregator() {}

    public static TelemetrySummaryDto aggregate(List<ChapterCompileTaskEntity> chapters) {
        long promptTokens = 0L;
        long cacheHitTokens = 0L;
        long completionTokens = 0L;
        BigDecimal cost = BigDecimal.ZERO;
        int totalCalls = 0;
        int fallbackCalls = 0;
        int degradedChapters = 0;
        long totalElapsedMs = 0L;

        if (chapters != null) {
            for (ChapterCompileTaskEntity ch : chapters) {
                if (ch == null) {
                    continue;
                }
                if (ch.getStatus() != null && ch.getStatus().contains("DEGRADED")) {
                    degradedChapters++;
                }
                if (ch.getElapsedMs() != null && ch.getElapsedMs() > 0) {
                    totalElapsedMs += ch.getElapsedMs();
                }
                JsonNode arr = JsonColumns.readTree(ch.getTokenUsageJson());
                if (arr == null || !arr.isArray()) {
                    continue;
                }
                for (JsonNode rec : arr) {
                    if (rec == null || !rec.isObject()) {
                        continue;
                    }
                    totalCalls++;
                    if (rec.path("fallback_used").asBoolean(false)) {
                        fallbackCalls++;
                    }
                    promptTokens += Math.max(0L, rec.path("prompt_tokens").asLong(0L));
                    cacheHitTokens += Math.max(0L, rec.path("cache_hit_tokens").asLong(0L));
                    completionTokens += Math.max(0L, rec.path("completion_tokens").asLong(0L));
                    cost = cost.add(parseNonNegativeCost(rec.path("cost_cny")));
                }
            }
        }

        double fallbackRate =
                totalCalls == 0
                        ? 0.0
                        : BigDecimal.valueOf((double) fallbackCalls / totalCalls)
                                .setScale(4, RoundingMode.HALF_UP)
                                .doubleValue();
        double roundedCost = cost.setScale(6, RoundingMode.HALF_UP).doubleValue();

        return TelemetrySummaryDto.builder()
                .totalLlmCalls(totalCalls)
                .fallbackCalls(fallbackCalls)
                .fallbackRate(fallbackRate)
                .promptTokens(promptTokens)
                .cacheHitTokens(cacheHitTokens)
                .completionTokens(completionTokens)
                .totalTokens(promptTokens + completionTokens)
                .estimatedCostCny(roundedCost)
                .degradedChapters(degradedChapters)
                .totalElapsedMs(totalElapsedMs)
                .build();
    }

    private static BigDecimal parseNonNegativeCost(JsonNode node) {
        if (node == null || node.isMissingNode() || node.isNull()) {
            return BigDecimal.ZERO;
        }
        BigDecimal value;
        if (node.isNumber()) {
            value = node.decimalValue();
        } else if (node.isTextual()) {
            String text = node.asText().trim();
            if (text.isEmpty()) {
                return BigDecimal.ZERO;
            }
            try {
                value = new BigDecimal(text);
            } catch (NumberFormatException ex) {
                return BigDecimal.ZERO;
            }
        } else {
            return BigDecimal.ZERO;
        }
        return value.compareTo(BigDecimal.ZERO) < 0 ? BigDecimal.ZERO : value;
    }
}
