package com.bishe.reader.modules.reading.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

/** interpretation_blocks：双源解读块（BOOK_CONTENT / EXTERNAL_EXTENSION），JSON 列以原文字符串读取后由 Jackson 解析。 */
@Data
@TableName("interpretation_blocks")
public class InterpretationBlockEntity {
    @TableId(type = IdType.AUTO)
    private Long id;

    private String taskId;
    private String bookId;
    private Integer chapterNo;
    private Integer seqNo;
    private String blockId;
    private String blockType;
    private String content;
    private String citedParaIdsJson;
    private String shortQuotesJson;
    private String recallLinksJson;
    private Boolean degradedToQuote;
    private Integer rewriteRound;
}
