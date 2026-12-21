package com.bishe.reader.modules.reading.dto;

import com.fasterxml.jackson.annotation.JsonAlias;
import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import java.util.List;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** 章节静态双源阅读资产（Caffeine 只读缓存；对外严格输出 camelCase）。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class ChapterReadingDto {
    private String bookId;
    private String bookTitle;
    private String copyrightPolicy;
    private boolean restricted;
    private String taskId;
    private int chapterNo;
    private String chapterTitle;
    private int sectionCount;
    private int paraCount;
    private int charCount;
    private Integer prevChapterNo;
    private Integer nextChapterNo;
    private int degradedBlockCount;
    private String status;
    private Double faithfulnessScore;
    private Double completenessScore;
    private Double concisenessRatio;
    private int rewriteRounds;
    private List<BlockDto> blocks;
    private List<CritiqueCardDto> critiqueCards;

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    public static class BlockDto {
        private String blockId;
        private int seqNo;
        private String blockType;
        private String content;
        private List<String> citedParaIds;
        private List<String> shortQuotes;
        private List<RecallLinkDto> recallLinks;
        private boolean degradedToQuote;
        private int rewriteRound;
    }

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    @JsonIgnoreProperties(ignoreUnknown = true)
    public static class RecallLinkDto {
        @JsonAlias("anchor_text")
        private String anchorText;

        @JsonAlias("target_chapter_no")
        private int targetChapterNo;

        @JsonAlias("target_para_id")
        private String targetParaId;

        private String reason;
    }

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    public static class CritiqueCardDto {
        private String cardId;
        private String claimText;
        private ArgumentSkeletonDto argumentSkeleton;
        private String verdict;
        private String reasoning;
        private List<EvidenceDto> evidences;
    }

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    @JsonIgnoreProperties(ignoreUnknown = true)
    public static class ArgumentSkeletonDto {
        private String premise;

        @JsonAlias("evidence_type")
        private String evidenceType;

        private String conclusion;
    }

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    @JsonIgnoreProperties(ignoreUnknown = true)
    public static class EvidenceDto {
        @JsonAlias("evidence_id")
        private String evidenceId;

        private String source;
        private String title;
        private String url;
        private String snippet;

        @JsonAlias("relevance_score")
        private Double relevanceScore;
    }
}
