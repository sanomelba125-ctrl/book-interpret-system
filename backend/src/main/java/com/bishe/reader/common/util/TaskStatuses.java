package com.bishe.reader.common.util;

import java.util.List;
import java.util.Set;

/** 编译任务与章节状态常量（统一 ReadingService / BookService / CompileService / DashboardService 判定口径）。 */
public final class TaskStatuses {

    public static final List<String> ACTIVE_JOB_STATUSES = List.of("QUEUED", "RUNNING");

    public static final List<String> READABLE_CHAPTER_STATUSES =
            List.of(
                    "COMPLETED",
                    "COMPLETED_DEGRADED",
                    "COMPLETED_CACHED",
                    "EVALUATED_PASS",
                    "EVALUATED_DEGRADED");

    private static final Set<String> READABLE_SET = Set.copyOf(READABLE_CHAPTER_STATUSES);
    private static final Set<String> ACTIVE_SET = Set.copyOf(ACTIVE_JOB_STATUSES);

    private TaskStatuses() {}

    public static boolean isActive(String status) {
        return status != null && ACTIVE_SET.contains(status);
    }

    public static boolean isReadable(String status) {
        return status != null && READABLE_SET.contains(status);
    }

    public static boolean isTerminal(String status) {
        if (status == null) {
            return false;
        }
        return isReadable(status) || "FAILED".equals(status) || "CANCELLED".equals(status);
    }
}
