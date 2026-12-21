package com.bishe.reader.modules.reading.dto;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** recall_link 跳段预览：受限沙箱书强制 fullText=null 且 shortQuote<=100 字。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class ParagraphPreviewDto {
    private String bookId;
    private int chapterNo;
    private int sectionNo;
    private String paraId;
    private String copyrightPolicy;
    private boolean restricted;
    private String shortQuote;
    private String fullText;
    private int charLen;
}
