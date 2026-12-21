package com.bishe.reader.modules.dashboard.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import java.time.LocalDateTime;
import lombok.Data;

/** block_rewrite_diffs：第一轨坐标级定点重写的前后文本与 unified diff 留痕。 */
@Data
@TableName("block_rewrite_diffs")
public class BlockRewriteDiffEntity {
    @TableId(type = IdType.AUTO)
    private Long id;

    private String taskId;
    private String bookId;
    private Integer chapterNo;
    private Integer roundNo;
    private String blockId;
    private String beforeContent;
    private String afterContent;
    private String unifiedDiff;
    private String targetedErrorTypesJson;
    private String addedFactIdsJson;
    private Boolean degradedToQuote;
    private Boolean changed;
    private LocalDateTime createdAt;
}
