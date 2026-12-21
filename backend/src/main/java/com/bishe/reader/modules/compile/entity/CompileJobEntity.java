package com.bishe.reader.modules.compile.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import java.time.LocalDateTime;
import lombok.Data;

/** compile_jobs：整书编译 / 单章刷新作业（由 Python 引擎写入，Java 只读）。 */
@Data
@TableName("compile_jobs")
public class CompileJobEntity {
    @TableId(type = IdType.AUTO)
    private Long id;

    private String taskId;
    private String bookId;
    private String jobType;
    private String targetChaptersJson;
    private String status;
    private String mode;
    private Boolean enableTrack2;
    private String aggPromptVersion;
    private Boolean forceRecompute;
    private Integer totalChapters;
    private Integer completedChapters;
    private String errorMessage;
    private LocalDateTime createdAt;
    private LocalDateTime updatedAt;
    private LocalDateTime finishedAt;
}
