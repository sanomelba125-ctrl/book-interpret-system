package com.bishe.reader.modules.compile.dto;

import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;
import java.util.List;
import lombok.Data;

/** 前端触发整书编译请求（不含 sourcePath，源文件绝对路径始终由服务端从 MySQL 读取）。 */
@Data
public class CompileBookRequest {
    @Size(max = 64)
    private String taskId;

    @Size(min = 1, max = 500, message = "chapters 长度必须在 1 到 500 之间；编译全书请省略该字段")
    private List<@NotNull(message = "chapters 不允许包含 null") @Min(1) Integer> chapters;

    @Pattern(regexp = "^(offline|live)$", message = "mode 仅允许 offline 或 live")
    private String mode = "offline";

    private Boolean enableTrack2 = Boolean.TRUE;

    private Boolean forceRecompute = Boolean.FALSE;

    @Size(max = 64)
    private String aggPromptVersion;

    @Min(0)
    @Max(5)
    private Integer maxRewriteRounds;
}
