package com.bishe.reader.modules.book.dto;

import java.time.LocalDateTime;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** 图书对外摘要（不暴露服务端文件系统绝对路径 sourcePath）。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class BookSummaryDto {
    private String bookId;
    private String title;
    private String author;
    private String copyrightPolicy;
    private boolean hasSourceFile;
    private int totalChapters;
    private int completedChapterCount;
    private String latestTaskId;
    private String latestTaskStatus;
    private LocalDateTime latestTaskUpdatedAt;
    private LocalDateTime createdAt;
}
