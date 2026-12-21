package com.bishe.reader.modules.book.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

/** book_paragraphs：四级解析后的原文段落（受限沙箱书严禁全文下发）。 */
@Data
@TableName("book_paragraphs")
public class BookParagraphEntity {
    @TableId(type = IdType.AUTO)
    private Long id;

    private String bookId;
    private Integer chapterNo;
    private Integer sectionNo;
    private String paraId;
    private String text;
    private Integer charLen;
}
