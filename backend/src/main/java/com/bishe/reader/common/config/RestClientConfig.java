package com.bishe.reader.common.config;

import com.bishe.reader.common.exception.BizException;
import com.bishe.reader.common.exception.ErrorCode;
import lombok.extern.slf4j.Slf4j;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.env.Environment;
import org.springframework.core.env.Profiles;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.web.client.RestClient;

/** 调用 Python AI 引擎内部接口的 RestClient：固定 baseUrl、连接/读取超时与 X-Internal-Token 请求头。 */
@Slf4j
@Configuration
public class RestClientConfig {

    public static final String INTERNAL_TOKEN_HEADER = "X-Internal-Token";

    @Bean
    public RestClient pythonEngineRestClient(
            RestClient.Builder builder, AppProperties appProperties, Environment environment) {
        AppProperties.PythonEngine cfg = appProperties.getPythonEngine();
        SimpleClientHttpRequestFactory factory = new SimpleClientHttpRequestFactory();
        factory.setConnectTimeout(cfg.getConnectTimeoutMs());
        factory.setReadTimeout(cfg.getReadTimeoutMs());
        RestClient.Builder b = builder.clone().baseUrl(cfg.getBaseUrl()).requestFactory(factory);
        String token = cfg.getInternalToken();
        if (token != null && !token.isBlank()) {
            b.defaultHeader(INTERNAL_TOKEN_HEADER, token.trim());
        } else if (!environment.acceptsProfiles(Profiles.of("test"))) {
            log.warn(
                    "app.python-engine.internal-token is blank outside test profile; internal calls will fail closed");
            b.requestInterceptor(
                    (request, body, execution) -> {
                        String path = request.getURI().getPath();
                        if (!"/internal/v1/health".equals(path)) {
                            throw new BizException(ErrorCode.INTERNAL_AUTH_NOT_CONFIGURED);
                        }
                        return execution.execute(request, body);
                    });
        }
        return b.build();
    }
}
