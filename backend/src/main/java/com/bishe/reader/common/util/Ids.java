package com.bishe.reader.common.util;

import com.bishe.reader.common.exception.BizException;
import com.bishe.reader.common.exception.ErrorCode;
import java.util.Locale;
import java.util.regex.Pattern;

/** 路径/标识符白名单校验：杜绝 {@code ..}、路径分隔符、控制字符与大小写绕过。 */
public final class Ids {

    public static final Pattern SAFE_ID = Pattern.compile("^[A-Za-z0-9_-]{1,64}$");
    public static final Pattern CANONICAL_BOOK_ID = Pattern.compile("^[a-z0-9_-]{1,64}$");
    public static final Pattern SAFE_PARA_ID = Pattern.compile("^[A-Za-z0-9_.:-]{1,64}$");

    private Ids() {}

    /** 校验并规范化为小写 bookId（消除 MySQL 大小写不敏感与 Caffeine 缓存键分歧）。 */
    public static String requireBookId(String bookId) {
        if (bookId == null) {
            throw new BizException(ErrorCode.INVALID_BOOK_ID);
        }
        String normalized = bookId.trim().toLowerCase(Locale.ROOT);
        if (!CANONICAL_BOOK_ID.matcher(normalized).matches()) {
            throw new BizException(ErrorCode.INVALID_BOOK_ID);
        }
        return normalized;
    }

    public static String requireTaskId(String taskId) {
        if (taskId == null || !SAFE_ID.matcher(taskId).matches()) {
            throw new BizException(ErrorCode.INVALID_TASK_ID);
        }
        return taskId;
    }

    /** 允许 null/空白（表示未指定），否则必须合法。 */
    public static String optionalTaskId(String taskId) {
        if (taskId == null || taskId.isBlank()) {
            return null;
        }
        return requireTaskId(taskId.trim());
    }

    public static String requireParaId(String paraId) {
        if (paraId == null || !SAFE_PARA_ID.matcher(paraId).matches() || paraId.contains("..")) {
            throw new BizException(ErrorCode.INVALID_PARA_ID);
        }
        return paraId;
    }

    public static int requireChapterNo(Integer chapterNo) {
        if (chapterNo == null || chapterNo < 1) {
            throw new BizException(ErrorCode.INVALID_CHAPTER_NO);
        }
        return chapterNo;
    }

    /** 由原始文件名派生 bookId：非法字符替换为下划线并截断到 64 位，结果为空时返回 null。 */
    public static String deriveBookId(String baseName) {
        if (baseName == null) {
            return null;
        }
        String s =
                baseName.toLowerCase(Locale.ROOT)
                        .replaceAll("[^a-z0-9_-]+", "_")
                        .replaceAll("_+", "_");
        s = s.replaceAll("^[_-]+|[_-]+$", "");
        if (s.isEmpty()) {
            return null;
        }
        return s.length() > 64 ? s.substring(0, 64) : s;
    }
}
