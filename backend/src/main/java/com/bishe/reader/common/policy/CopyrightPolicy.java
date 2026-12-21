package com.bishe.reader.common.policy;

import com.bishe.reader.common.exception.BizException;
import com.bishe.reader.common.exception.ErrorCode;
import java.util.Locale;

/** 版权策略：公版全量对照 / 受限沙箱（仅允许 <= 100 字短引文）。 */
public enum CopyrightPolicy {
    PUBLIC_DOMAIN,
    RESTRICTED_SANDBOX;

    /** 严格解析：null/空白返回 null，非法值抛 400。 */
    public static CopyrightPolicy parseOrNull(String raw) {
        if (raw == null || raw.isBlank()) {
            return null;
        }
        try {
            return CopyrightPolicy.valueOf(raw.trim().toUpperCase(Locale.ROOT));
        } catch (IllegalArgumentException ex) {
            throw new BizException(ErrorCode.INVALID_COPYRIGHT_POLICY);
        }
    }

    /** 宽松解析数据库存量值：未知或空值一律按最严格的受限沙箱处理（fail-closed）。 */
    public static CopyrightPolicy fromDbValue(String raw) {
        if (raw == null) {
            return RESTRICTED_SANDBOX;
        }
        try {
            return CopyrightPolicy.valueOf(raw.trim().toUpperCase(Locale.ROOT));
        } catch (IllegalArgumentException ex) {
            return RESTRICTED_SANDBOX;
        }
    }
}
