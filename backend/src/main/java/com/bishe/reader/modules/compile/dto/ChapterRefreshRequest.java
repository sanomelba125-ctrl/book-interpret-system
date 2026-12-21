package com.bishe.reader.modules.compile.dto;

import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;
import lombok.Data;

/** 前端触发单章 / agg_prompt_version 增量刷新请求。 */
@Data
public class ChapterRefreshRequest {
    @Size(max = 64)
    private String taskId;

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
