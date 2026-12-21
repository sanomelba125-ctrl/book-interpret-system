package com.bishe.reader.common.policy;

import com.bishe.reader.common.exception.BizException;
import com.bishe.reader.common.exception.ErrorCode;
import java.util.ArrayList;
import java.util.List;
import java.util.regex.Pattern;

/**
 * 版权沙箱硬护栏（纯字符串规则，零 AI 推理）。
 *
 * <p>与 Python 端 {@code core.schemas.truncate_quote} 语义一致：折叠空白后硬截断到 {@code <= maxLen} 个字符（超长时保留
 * maxLen-1 个字符 + 省略号）。按 Unicode 码点计数，避免截断代理对产生乱码。
 */
public final class CopyrightGuard {

    public static final int MAX_QUOTE_LEN = 100;
    private static final String ELLIPSIS = "…";
    private static final Pattern WHITESPACE = Pattern.compile("[\\s\\p{Z}\\u00A0\\u3000]+");

    private CopyrightGuard() {}

    public static String truncateQuote(String text) {
        return truncateQuote(text, MAX_QUOTE_LEN);
    }

    public static String truncateQuote(String text, int maxLen) {
        if (text == null) {
            return "";
        }
        if (maxLen < 1) {
            throw new IllegalArgumentException("maxLen must be >= 1");
        }
        String cleaned = WHITESPACE.matcher(text).replaceAll(" ").trim();
        if (cleaned.length() <= maxLen) {
            return cleaned;
        }
        // 同时保证 String.length()（UTF-16 单元）<= maxLen，前端 JS 的 .length 校验同样通过
        StringBuilder sb = new StringBuilder();
        int budget = maxLen - ELLIPSIS.length();
        int i = 0;
        while (i < cleaned.length()) {
            int cp = cleaned.codePointAt(i);
            int units = Character.charCount(cp);
            if (sb.length() + units > budget) {
                break;
            }
            sb.appendCodePoint(cp);
            i += units;
        }
        return sb.toString().stripTrailing() + ELLIPSIS;
    }

    public static boolean isRestricted(String policy) {
        return CopyrightPolicy.fromDbValue(policy) == CopyrightPolicy.RESTRICTED_SANDBOX;
    }

    /** 受限沙箱禁止下发原文全文：直接抛 403 COPYRIGHT_SANDBOX_RESTRICTED。 */
    public static void assertFullTextAllowed(String policy) {
        if (isRestricted(policy)) {
            throw new BizException(ErrorCode.COPYRIGHT_SANDBOX_RESTRICTED);
        }
    }

    /** 防御式清洗：剔除空引文，每条强制 <= 100 字符。 */
    public static List<String> sanitizeQuotes(List<String> quotes) {
        List<String> out = new ArrayList<>();
        if (quotes == null) {
            return out;
        }
        for (String q : quotes) {
            if (q == null) {
                continue;
            }
            String cleaned = truncateQuote(q, MAX_QUOTE_LEN);
            if (!cleaned.isEmpty()) {
                out.add(cleaned);
            }
        }
        return out;
    }
}
