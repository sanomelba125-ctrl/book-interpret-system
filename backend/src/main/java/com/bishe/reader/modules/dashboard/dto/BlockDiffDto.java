package com.bishe.reader.modules.dashboard.dto;

import java.time.LocalDateTime;
import java.util.List;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** 坐标级局部重写 Diff 明细。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class BlockDiffDto {
    private int roundNo;
    private String blockId;
    private String beforeContent;
    private String afterContent;
    private String unifiedDiff;
    private List<String> targetedErrorTypes;
    private List<String> addedFactIds;
    private boolean degradedToQuote;
    private boolean changed;
    private LocalDateTime createdAt;
}
