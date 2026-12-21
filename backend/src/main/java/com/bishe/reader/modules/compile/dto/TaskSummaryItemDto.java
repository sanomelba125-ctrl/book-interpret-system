package com.bishe.reader.modules.compile.dto;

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
public class TaskSummaryItemDto {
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
}
