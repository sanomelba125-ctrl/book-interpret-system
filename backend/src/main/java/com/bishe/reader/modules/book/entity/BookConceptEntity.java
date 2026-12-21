package com.bishe.reader.modules.book.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import java.time.LocalDateTime;
import lombok.Data;

/** book_concepts：书级轻量全局概念记忆表（GCEMB <= 80）持久化快照。 */
@Data
@TableName("book_concepts")
public class BookConceptEntity {
    @TableId(type = IdType.AUTO)
    private Long id;

    private String taskId;
    private String bookId;
    private Integer seqNo;
    private String concept;
    private String aliasesJson;
    private Integer firstChapterNo;
    private String firstParaId;
    private String briefDef;
    private LocalDateTime createdAt;
}
