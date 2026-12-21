package com.bishe.reader.modules.dashboard.dto;

import com.bishe.reader.modules.compile.dto.TelemetrySummaryDto;
import java.util.List;
import java.util.Map;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** 面向 PC 看板 ECharts 的聚合指标载荷。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class DashboardMetricsDto {
    private String bookId;
    private String bookTitle;
    private String copyrightPolicy;
    private String taskId;
    private List<ChapterMetricDto> chapters;
    private Map<String, Integer> verdictDistribution;
    private TelemetrySummaryDto telemetrySummary;

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    public static class ChapterMetricDto {
        private int chapterNo;
        private String chapterTitle;
        private String status;
        private Double faithfulnessScore;
        private Double completenessScore;
        private Double concisenessRatio;
        private int rewriteRounds;
        private int degradedBlockCount;
        private long elapsedMs;
    }
}
