package com.bishe.reader.common.util;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.json.JsonMapper;
import java.util.ArrayList;
import java.util.List;
import lombok.extern.slf4j.Slf4j;

/** MySQL JSON 列的容错解析工具：解析失败返回空值并记录告警，绝不让脏数据打崩只读接口。 */
@Slf4j
public final class JsonColumns {

    private static final ObjectMapper MAPPER =
            JsonMapper.builder()
                    .disable(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES)
                    .findAndAddModules()
                    .build();

    private JsonColumns() {}

    public static ObjectMapper mapper() {
        return MAPPER;
    }

    public static JsonNode readTree(String json) {
        if (json == null || json.isBlank()) {
            return null;
        }
        try {
            return MAPPER.readTree(json);
        } catch (Exception ex) {
            log.warn("invalid json column ignored: {}", ex.getClass().getSimpleName());
            return null;
        }
    }

    public static List<String> readStringList(String json) {
        JsonNode node = readTree(json);
        List<String> out = new ArrayList<>();
        if (node == null || !node.isArray()) {
            return out;
        }
        for (JsonNode n : node) {
            if (n != null && !n.isNull()) {
                out.add(n.isTextual() ? n.asText() : n.toString());
            }
        }
        return out;
    }

    public static List<Integer> readIntList(String json) {
        JsonNode node = readTree(json);
        List<Integer> out = new ArrayList<>();
        if (node == null || !node.isArray()) {
            return out;
        }
        for (JsonNode n : node) {
            if (n != null && n.canConvertToInt()) {
                out.add(n.asInt());
            }
        }
        return out;
    }

    public static <T> List<T> readList(String json, TypeReference<List<T>> type) {
        JsonNode node = readTree(json);
        if (node == null || !node.isArray()) {
            return new ArrayList<>();
        }
        try {
            List<T> list = MAPPER.convertValue(node, type);
            return list == null ? new ArrayList<>() : list;
        } catch (IllegalArgumentException ex) {
            log.warn("json list conversion failed: {}", ex.getClass().getSimpleName());
            return new ArrayList<>();
        }
    }

    public static <T> T readObject(String json, Class<T> type) {
        JsonNode node = readTree(json);
        if (node == null || !node.isObject()) {
            return null;
        }
        try {
            return MAPPER.convertValue(node, type);
        } catch (IllegalArgumentException ex) {
            log.warn("json object conversion failed: {}", ex.getClass().getSimpleName());
            return null;
        }
    }
}
