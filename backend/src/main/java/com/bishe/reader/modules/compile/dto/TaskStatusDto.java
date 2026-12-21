package com.bishe.reader.modules.compile.dto;

import com.fasterxml.jackson.databind.JsonNode;
import java.time.LocalDateTime;
import java.util.List;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class TaskStatusDto {
    private String taskId;
    private String bookId;
    private String jobType;
    private List<Integer> targetChapters;
    private String status;
    private String mode;
    private boolean enableTrack2;
    private String aggPromptVersion;
    private boolean forceRecompute;
    private int totalChapters;
    private int completedChapters;
    private String errorMessage;
    private LocalDateTime createdAt;
    private LocalDateTime updatedAt;
    private LocalDateTime finishedAt;
    private List<ChapterStatusDto> chapters;
    private TelemetrySummaryDto metrics;

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    public static class ChapterStatusDto {
        private int chapterNo;
        private String status;
        private String keyParse;
        private String keyGen;
        private String keyEval;
        private String keyAgg;
        private Double faithfulnessScore;
        private Double completenessScore;
        private Double concisenessRatio;
        private int rewriteRounds;
        private JsonNode tokenUsage;
        private long elapsedMs;
        private LocalDateTime updatedAt;
    }
}
