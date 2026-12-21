package com.bishe.reader.common.config;

import com.fasterxml.jackson.core.JsonParser;
import com.fasterxml.jackson.databind.DeserializationContext;
import com.fasterxml.jackson.datatype.jsr310.deser.LocalDateTimeDeserializer;
import com.fasterxml.jackson.datatype.jsr310.ser.LocalDateTimeSerializer;
import java.io.IOException;
import java.time.Instant;
import java.time.LocalDateTime;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import org.springframework.boot.autoconfigure.jackson.Jackson2ObjectMapperBuilderCustomizer;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/** 统一将数据库 UTC {@link LocalDateTime} 序列化为显式带 {@code Z} 后缀的 ISO-8601 UTC 时间戳。 */
@Configuration
public class JacksonUtcConfig {

    public static final DateTimeFormatter UTC_LOCAL_DATE_TIME_FORMATTER =
            DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss'Z'");

    @Bean
    public Jackson2ObjectMapperBuilderCustomizer utcLocalDateTimeCustomizer() {
        return builder ->
                builder.serializers(new LocalDateTimeSerializer(UTC_LOCAL_DATE_TIME_FORMATTER))
                        .deserializers(new FlexibleUtcLocalDateTimeDeserializer());
    }

    static class FlexibleUtcLocalDateTimeDeserializer extends LocalDateTimeDeserializer {
        FlexibleUtcLocalDateTimeDeserializer() {
            super(DateTimeFormatter.ISO_LOCAL_DATE_TIME);
        }

        @Override
        public LocalDateTime deserialize(JsonParser parser, DeserializationContext context)
                throws IOException {
            if (parser.currentToken() != null && parser.currentToken().isScalarValue()) {
                String text = parser.getValueAsString();
                if (text != null) {
                    String trimmed = text.trim();
                    if (trimmed.endsWith("Z") || trimmed.endsWith("z")) {
                        return Instant.parse(trimmed).atOffset(ZoneOffset.UTC).toLocalDateTime();
                    }
                    if (trimmed.length() > 10
                            && (trimmed.indexOf('+', 10) > 0 || trimmed.indexOf('-', 10) > 0)) {
                        return OffsetDateTime.parse(trimmed)
                                .withOffsetSameInstant(ZoneOffset.UTC)
                                .toLocalDateTime();
                    }
                }
            }
            return super.deserialize(parser, context);
        }
    }
}
