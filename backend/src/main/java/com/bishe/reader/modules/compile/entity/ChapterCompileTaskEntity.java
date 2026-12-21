package com.bishe.reader.modules.compile.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import java.time.LocalDateTime;
import lombok.Data;

/** chapter_compile_tasks：章节级四级哈希、质检分数与 Token 遥测（Java 只读）。 */
@Data
@TableName("chapter_compile_tasks")
public class ChapterCompileTaskEntity {
    @TableId(type = IdType.AUTO)
    private Long id;

    private String taskId;
    private String bookId;
    private Integer chapterNo;
    private String status;
    private String keyParse;
    private String keyGen;
    private String keyEval;
    private String keyAgg;
    private Double faithfulnessScore;
    private Double completenessScore;
    private Double concisenessRatio;
    private Integer rewriteRounds;
    private String tokenUsageJson;
    private Long elapsedMs;
    private LocalDateTime updatedAt;
}
