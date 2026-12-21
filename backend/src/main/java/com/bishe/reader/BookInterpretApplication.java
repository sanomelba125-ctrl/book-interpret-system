package com.bishe.reader;

import org.mybatis.spring.annotation.MapperScan;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.context.properties.ConfigurationPropertiesScan;
import org.springframework.cache.annotation.EnableCaching;

/**
 * 图书层级化解读与质量核验系统 - Java 业务后端入口。
 *
 * <p>职责边界：上传/版权策略/任务代理/只读资产分发/看板聚合。严格零 AI 推理逻辑，所有生成与核验均由 Python 引擎完成。
 */
@SpringBootApplication
@EnableCaching
@ConfigurationPropertiesScan
@MapperScan("com.bishe.reader.modules.*.mapper")
public class BookInterpretApplication {

    public static void main(String[] args) {
        SpringApplication.run(BookInterpretApplication.class, args);
    }
}
