package com.bishe.reader.modules.dashboard.dto;

import java.util.Map;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** PC 管理看板首页全库聚合概览。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class DashboardOverviewDto {
    private int totalBooks;
    private int publicDomainCount;
    private int restrictedSandboxCount;
    private int totalCompiledChapters;
    private Double avgFaithfulnessScore;
    private Double avgCompletenessScore;
    private int totalCritiqueCards;
    private Map<String, Integer> verdictDistribution;
    private int totalLlmCalls;
    private int fallbackCalls;
    private double fallbackRate;
    private double totalEstimatedCostCny;
}
