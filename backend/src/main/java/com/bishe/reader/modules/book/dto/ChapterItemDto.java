package com.bishe.reader.modules.book.dto;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** 章节目录项（融合 book_chapters 与最新 chapter_compile_tasks 状态/评分）。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class ChapterItemDto {
    private int chapterNo;
    private String chapterTitle;
    private int sectionCount;
    private int paraCount;
    private int charCount;
    private String latestTaskId;
    private String status;
    private Double faithfulnessScore;
    private Double completenessScore;
    private Double concisenessRatio;
    private int rewriteRounds;
    private long elapsedMs;
    private boolean hasReading;
    private int degradedBlockCount;
    private int critiqueCardCount;
}
