package com.bishe.reader.modules.compile.client;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.header;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.jsonPath;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.method;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withStatus;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withSuccess;

import com.bishe.reader.common.config.RestClientConfig;
import com.bishe.reader.common.exception.BizException;
import com.bishe.reader.modules.compile.client.PythonEngineClient.PyCompileBookPayload;
import com.bishe.reader.modules.compile.dto.AiHealthDto;
import com.bishe.reader.modules.compile.dto.CompileAcceptedDto;
import java.util.List;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpMethod;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.test.web.client.MockRestServiceServer;
import org.springframework.web.client.RestClient;

class PythonEngineClientTest {

    private MockRestServiceServer server;
    private PythonEngineClient client;

    @BeforeEach
    void setUp() {
        RestClient.Builder builder =
                RestClient.builder()
                        .baseUrl("http://127.0.0.1:8000")
                        .defaultHeader(RestClientConfig.INTERNAL_TOKEN_HEADER, "secret-token-123");
        server = MockRestServiceServer.bindTo(builder).build();
        client = new PythonEngineClient(builder.build());
    }

    @Test
    void getHealthDeserializesSnakeCaseIntoCamelCaseDto() {
        server.expect(requestTo("http://127.0.0.1:8000/internal/v1/health"))
                .andExpect(method(HttpMethod.GET))
                .andExpect(header(RestClientConfig.INTERNAL_TOKEN_HEADER, "secret-token-123"))
                .andRespond(
                        withSuccess(
                                "{\"status\":\"ok\",\"db_dialect\":\"mysql\",\"db_ok\":true,"
                                        + "\"llm_configured\":true,\"llm_gen_model\":\"deepseek-flash\","
                                        + "\"llm_eval_model\":\"deepseek-flash\","
                                        + "\"embedding_provider\":\"local_hash\",\"active_jobs\":2}",
                                MediaType.APPLICATION_JSON));

        AiHealthDto health = client.getHealth();
        assertThat(health.getStatus()).isEqualTo("ok");
        assertThat(health.getDbDialect()).isEqualTo("mysql");
        assertThat(health.isDbOk()).isTrue();
        assertThat(health.isLlmConfigured()).isTrue();
        assertThat(health.getLlmGenModel()).isEqualTo("deepseek-flash");
        assertThat(health.getEmbeddingProvider()).isEqualTo("local_hash");
        assertThat(health.getActiveJobs()).isEqualTo(2);
        server.verify();
    }

    @Test
    void compileBookSendsSnakeCasePayloadAndInternalTokenHeader() {
        server.expect(requestTo("http://127.0.0.1:8000/internal/v1/compile/book"))
                .andExpect(method(HttpMethod.POST))
                .andExpect(header(RestClientConfig.INTERNAL_TOKEN_HEADER, "secret-token-123"))
                .andExpect(jsonPath("$.book_id").value("demo"))
                .andExpect(jsonPath("$.source_path").value("demo/source.epub"))
                .andExpect(jsonPath("$.copyright_policy").value("PUBLIC_DOMAIN"))
                .andRespond(
                        withStatus(HttpStatus.ACCEPTED)
                                .contentType(MediaType.APPLICATION_JSON)
                                .body(
                                        "{\"task_id\":\"t_1\",\"book_id\":\"demo\","
                                                + "\"job_type\":\"BOOK_COMPILE\",\"status\":\"QUEUED\"}"));

        CompileAcceptedDto accepted =
                client.compileBook(
                        PyCompileBookPayload.builder()
                                .bookId("demo")
                                .sourcePath("demo/source.epub")
                                .copyrightPolicy("PUBLIC_DOMAIN")
                                .chapters(List.of(1))
                                .mode("offline")
                                .enableTrack2(true)
                                .build());
        assertThat(accepted.getTaskId()).isEqualTo("t_1");
        assertThat(accepted.getStatus()).isEqualTo("QUEUED");
        server.verify();
    }

    @Test
    void translates422To400AndRedactsLocalPaths() {
        server.expect(requestTo("http://127.0.0.1:8000/internal/v1/compile/book"))
                .andRespond(
                        withStatus(HttpStatus.UNPROCESSABLE_ENTITY)
                                .contentType(MediaType.APPLICATION_JSON)
                                .body(
                                        "{\"detail\":[{\"msg\":\"missing file D:\\\\secret\\\\a.epub\"}]}"));

        assertThatThrownBy(
                        () ->
                                client.compileBook(
                                        PyCompileBookPayload.builder().bookId("b").build()))
                .isInstanceOf(BizException.class)
                .hasFieldOrPropertyWithValue("status", 400)
                .hasFieldOrPropertyWithValue("errorCode", "AI_ENGINE_REJECTED")
                .hasMessageContaining("[REDACTED_PATH]")
                .hasMessageNotContaining("D:\\secret");
    }

    @Test
    void redactsPosixUncAndDatabaseUrisFromErrorDetail() {
        server.expect(requestTo("http://127.0.0.1:8000/internal/v1/compile/book"))
                .andRespond(
                        withStatus(HttpStatus.BAD_REQUEST)
                                .contentType(MediaType.APPLICATION_JSON)
                                .body(
                                        "{\"detail\":\"failed /app/data/a.epub and /home/user/b.txt "
                                                + "and /opt/x/c.txt and \\\\\\\\srv\\\\share\\\\d.epub "
                                                + "via mysql+pymysql://root:pass@127.0.0.1/db "
                                                + "or jdbc:mysql://127.0.0.1:3306/bishe\"}"));

        assertThatThrownBy(
                        () ->
                                client.compileBook(
                                        PyCompileBookPayload.builder().bookId("b").build()))
                .isInstanceOf(BizException.class)
                .hasFieldOrPropertyWithValue("status", 400)
                .hasMessageContaining("[REDACTED_PATH]")
                .hasMessageContaining("[REDACTED_URI]")
                .hasMessageNotContaining("/app/data")
                .hasMessageNotContaining("/home/user")
                .hasMessageNotContaining("/opt/x")
                .hasMessageNotContaining("srv\\share")
                .hasMessageNotContaining("mysql+pymysql")
                .hasMessageNotContaining("jdbc:mysql");
    }

    @Test
    void translates401To502And409To409And503To502() {
        server.expect(requestTo("http://127.0.0.1:8000/internal/v1/compile/book"))
                .andRespond(
                        withStatus(HttpStatus.UNAUTHORIZED)
                                .contentType(MediaType.APPLICATION_JSON)
                                .body("{\"detail\":\"invalid token\"}"));

        assertThatThrownBy(
                        () ->
                                client.compileBook(
                                        PyCompileBookPayload.builder().bookId("b").build()))
                .isInstanceOf(BizException.class)
                .hasFieldOrPropertyWithValue("status", 502)
                .hasFieldOrPropertyWithValue("errorCode", "AI_ENGINE_ERROR");

        server.reset();
        server.expect(requestTo("http://127.0.0.1:8000/internal/v1/compile/book"))
                .andRespond(
                        withStatus(HttpStatus.CONFLICT)
                                .contentType(MediaType.APPLICATION_JSON)
                                .body("{\"detail\":\"book busy\"}"));

        assertThatThrownBy(
                        () ->
                                client.compileBook(
                                        PyCompileBookPayload.builder().bookId("b").build()))
                .isInstanceOf(BizException.class)
                .hasFieldOrPropertyWithValue("status", 409)
                .hasFieldOrPropertyWithValue("errorCode", "AI_ENGINE_BUSY");

        server.reset();
        server.expect(requestTo("http://127.0.0.1:8000/internal/v1/health"))
                .andRespond(
                        withStatus(HttpStatus.SERVICE_UNAVAILABLE)
                                .contentType(MediaType.APPLICATION_JSON)
                                .body("{\"detail\":\"auth not configured\"}"));

        assertThatThrownBy(() -> client.getHealth())
                .isInstanceOf(BizException.class)
                .hasFieldOrPropertyWithValue("status", 502)
                .hasFieldOrPropertyWithValue("errorCode", "AI_ENGINE_UNAVAILABLE");
    }
}
