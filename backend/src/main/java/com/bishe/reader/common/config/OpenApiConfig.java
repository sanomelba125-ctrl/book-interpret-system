package com.bishe.reader.common.config;

import io.swagger.v3.oas.models.OpenAPI;
import io.swagger.v3.oas.models.info.Info;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/** OpenAPI 3 元数据配置（供 Phase-3 Vue 3 管理看板与 Uni-app 伴读端接口对接）。 */
@Configuration
public class OpenApiConfig {

    @Bean
    public OpenAPI bookInterpretOpenApi() {
        return new OpenAPI()
                .info(
                        new Info()
                                .title("图书层级化解读与质量核验系统 - Java 业务后端 API")
                                .version("0.2.0")
                                .description(
                                        "负责图书上传与版权沙箱策略控制、异步编译任务调度代理、只读静态双源阅读资产分发（<= 200 ms）与 PC 质检看板聚合统计（零 AI 推理）。"));
    }
}
