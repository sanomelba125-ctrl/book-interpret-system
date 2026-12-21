package com.bishe.reader.modules.reading.dto;

import java.util.List;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** 公版书章节原文列表（受限沙箱书访问该接口将被 403 硬拦截）。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class ChapterParagraphsDto {
    private String bookId;
    private int chapterNo;
    private String copyrightPolicy;
    private List<ParagraphItemDto> paragraphs;

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    public static class ParagraphItemDto {
        private String paraId;
        private int sectionNo;
        private String text;
        private int charLen;
    }
}
