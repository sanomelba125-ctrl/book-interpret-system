package com.bishe.reader.modules.book.dto;

import java.util.List;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** 图书轻量全局概念记忆表（GCEMB <= 80）只读响应载荷。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class BookConceptsDto {
    private String bookId;
    private String bookTitle;
    private String copyrightPolicy;
    private String taskId;
    private int totalCount;
    private List<ConceptItemDto> concepts;

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    public static class ConceptItemDto {
        private int seqNo;
        private String concept;
        private List<String> aliases;
        private int firstChapterNo;
        private String firstParaId;
        private String briefDef;
    }
}
