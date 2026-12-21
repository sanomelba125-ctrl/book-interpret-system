package com.bishe.reader.modules.book.dto;

import java.time.LocalDateTime;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** 图书详情（含已解析章节数与最新编译任务摘要）。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class BookDetailDto {
    private String bookId;
    private String title;
    private String author;
    private String copyrightPolicy;
    private boolean hasSourceFile;
    private int totalChapters;
    private int parsedChapterCount;
    private LatestTaskDto latestTask;
    private LocalDateTime createdAt;

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    public static class LatestTaskDto {
        private String taskId;
        private String jobType;
        private String status;
        private String mode;
        private int totalChapters;
        private int completedChapters;
        private String errorMessage;
        private LocalDateTime updatedAt;
        private LocalDateTime finishedAt;
    }
}
