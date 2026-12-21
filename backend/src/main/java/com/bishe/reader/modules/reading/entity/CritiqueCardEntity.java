package com.bishe.reader.modules.reading.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

/** critique_cards：第二轨批判核验卡片。 */
@Data
@TableName("critique_cards")
public class CritiqueCardEntity {
    @TableId(type = IdType.AUTO)
    private Long id;

    private String taskId;
    private String bookId;
    private Integer chapterNo;
    private String cardId;
    private String claimText;
    private String skeletonJson;
    private String verdict;
    private String reasoning;
    private String evidencesJson;
}
