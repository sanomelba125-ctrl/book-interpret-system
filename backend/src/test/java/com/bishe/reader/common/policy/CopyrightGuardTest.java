package com.bishe.reader.common.policy;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.bishe.reader.common.exception.BizException;
import java.util.Arrays;
import java.util.List;
import org.junit.jupiter.api.Test;

class CopyrightGuardTest {

    @Test
    void truncateQuoteCollapsesWhitespaceAndCapsAt100Chars() {
        String longText = "The   division\n\tof\u3000labour " + "word ".repeat(40);
        String out = CopyrightGuard.truncateQuote(longText);

        assertThat(out).hasSizeLessThanOrEqualTo(100);
        assertThat(out).endsWith("…");
        assertThat(out).doesNotContain("  ").doesNotContain("\n").doesNotContain("\u3000");
    }

    @Test
    void truncateQuoteHandlesNullShortAndUnicodeSurrogates() {
        assertThat(CopyrightGuard.truncateQuote(null)).isEmpty();
        assertThat(CopyrightGuard.truncateQuote("  hello   world  ")).isEqualTo("hello world");

        String emojiLong = "😀".repeat(80);
        String out = CopyrightGuard.truncateQuote(emojiLong, 100);
        assertThat(out.length()).isLessThanOrEqualTo(100);
        assertThat(out).endsWith("…");
        assertThat(Character.isHighSurrogate(out.charAt(out.length() - 2))).isFalse();
    }

    @Test
    void assertFullTextAllowedIsFailClosed() {
        CopyrightGuard.assertFullTextAllowed("PUBLIC_DOMAIN");

        assertThatThrownBy(() -> CopyrightGuard.assertFullTextAllowed("RESTRICTED_SANDBOX"))
                .isInstanceOf(BizException.class)
                .hasFieldOrPropertyWithValue("status", 403)
                .hasFieldOrPropertyWithValue("errorCode", "COPYRIGHT_SANDBOX_RESTRICTED");

        assertThatThrownBy(() -> CopyrightGuard.assertFullTextAllowed(null))
                .isInstanceOf(BizException.class)
                .hasFieldOrPropertyWithValue("status", 403);

        assertThatThrownBy(() -> CopyrightGuard.assertFullTextAllowed("UNKNOWN_VALUE"))
                .isInstanceOf(BizException.class)
                .hasFieldOrPropertyWithValue("status", 403);
    }

    @Test
    void sanitizeQuotesDropsBlanksAndTruncatesEachItem() {
        List<String> out =
                CopyrightGuard.sanitizeQuotes(
                        Arrays.asList("   ", "\u00A0\u00A0", null, "a".repeat(150), "ok\u00A0text"));
        assertThat(out).hasSize(2);
        assertThat(out.get(0)).hasSize(100).endsWith("…");
        assertThat(out.get(1)).isEqualTo("ok text");
    }
}
