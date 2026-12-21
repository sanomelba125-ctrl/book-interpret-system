package com.bishe.reader.modules.compile.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.bishe.reader.modules.compile.dto.TelemetrySummaryDto;
import com.bishe.reader.modules.compile.entity.ChapterCompileTaskEntity;
import java.util.List;
import org.junit.jupiter.api.Test;

class TokenTelemetryAggregatorTest {

    @Test
    void aggregatesNumericAndStringCostsAndClampsNegatives() {
        ChapterCompileTaskEntity ch1 = new ChapterCompileTaskEntity();
        ch1.setStatus("COMPLETED_DEGRADED");
        ch1.setElapsedMs(150L);
        ch1.setTokenUsageJson(
                "[{\"prompt_tokens\":100,\"cache_hit_tokens\":20,\"completion_tokens\":50,\"cost_cny\":0.0015,\"fallback_used\":false},"
                        + "{\"prompt_tokens\":-10,\"cache_hit_tokens\":5,\"completion_tokens\":30,\"cost_cny\":\"0.0025\",\"fallback_used\":true},"
                        + "{\"prompt_tokens\":40,\"completion_tokens\":10,\"cost_cny\":-5.0,\"fallback_used\":false},"
                        + "{\"prompt_tokens\":10,\"completion_tokens\":10,\"cost_cny\":\"not-a-num\",\"fallback_used\":false}]");

        ChapterCompileTaskEntity ch2 = new ChapterCompileTaskEntity();
        ch2.setStatus("COMPLETED");
        ch2.setElapsedMs(-99L);
        ch2.setTokenUsageJson("{malformed-json");

        TelemetrySummaryDto dto = TokenTelemetryAggregator.aggregate(List.of(ch1, ch2));
        assertThat(dto.getTotalLlmCalls()).isEqualTo(4);
        assertThat(dto.getFallbackCalls()).isEqualTo(1);
        assertThat(dto.getFallbackRate()).isEqualTo(0.25);
        assertThat(dto.getPromptTokens()).isEqualTo(150L);
        assertThat(dto.getCacheHitTokens()).isEqualTo(25L);
        assertThat(dto.getCompletionTokens()).isEqualTo(100L);
        assertThat(dto.getTotalTokens()).isEqualTo(250L);
        assertThat(dto.getEstimatedCostCny()).isEqualTo(0.004);
        assertThat(dto.getDegradedChapters()).isEqualTo(1);
        assertThat(dto.getTotalElapsedMs()).isEqualTo(150L);
    }

    @Test
    void handlesNullAndEmptyInputSafely() {
        TelemetrySummaryDto empty = TokenTelemetryAggregator.aggregate(null);
        assertThat(empty.getTotalLlmCalls()).isZero();
        assertThat(empty.getFallbackRate()).isZero();
        assertThat(empty.getEstimatedCostCny()).isZero();
    }
}
