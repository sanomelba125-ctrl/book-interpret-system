package com.bishe.reader.common.config;

import java.util.ArrayList;
import java.util.List;
import lombok.Data;
import org.springframework.boot.context.properties.ConfigurationProperties;

/** 应用自定义配置（app.*）。内部令牌仅用于请求头注入，严禁写日志或回显。 */
@Data
@ConfigurationProperties("app")
public class AppProperties {

    private PythonEngine pythonEngine = new PythonEngine();
    private Storage storage = new Storage();
    private Cors cors = new Cors();

    @Data
    public static class PythonEngine {
        private String baseUrl = "http://127.0.0.1:8000";
        private String internalToken = "";
        private int connectTimeoutMs = 5000;
        private int readTimeoutMs = 15000;

        @Override
        public String toString() {
            return "PythonEngine(baseUrl="
                    + baseUrl
                    + ", internalToken=***, connectTimeoutMs="
                    + connectTimeoutMs
                    + ", readTimeoutMs="
                    + readTimeoutMs
                    + ")";
        }
    }

    @Data
    public static class Storage {
        private String uploadDir = "../storage/uploads";
    }

    @Data
    public static class Cors {
        private List<String> allowedOrigins = new ArrayList<>();
        private List<String> allowedOriginPatterns =
                new ArrayList<>(
                        List.of(
                                "http://localhost:*",
                                "http://127.0.0.1:*",
                                "http://192.168.*:*",
                                "http://172.16.*:*",
                                "http://172.17.*:*",
                                "http://172.18.*:*",
                                "http://172.19.*:*",
                                "http://172.20.*:*",
                                "http://172.21.*:*",
                                "http://172.22.*:*",
                                "http://172.23.*:*",
                                "http://172.24.*:*",
                                "http://172.25.*:*",
                                "http://172.26.*:*",
                                "http://172.27.*:*",
                                "http://172.28.*:*",
                                "http://172.29.*:*",
                                "http://172.30.*:*",
                                "http://172.31.*:*",
                                "http://10.*:*"));
    }
}
