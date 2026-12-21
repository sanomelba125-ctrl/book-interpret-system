package com.bishe.reader.modules;

import static org.assertj.core.api.Assertions.assertThat;
import static org.hamcrest.Matchers.containsString;
import static org.hamcrest.Matchers.nullValue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.reset;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.multipart;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.options;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.patch;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.bishe.reader.common.config.RestClientConfig;
import com.bishe.reader.common.exception.BizException;
import com.bishe.reader.common.exception.ErrorCode;
import com.bishe.reader.common.util.JsonColumns;
import com.bishe.reader.modules.book.entity.BookChapterEntity;
import com.bishe.reader.modules.book.entity.BookEntity;
import com.bishe.reader.modules.book.entity.BookParagraphEntity;
import com.bishe.reader.modules.book.mapper.BookChapterMapper;
import com.bishe.reader.modules.book.mapper.BookMapper;
import com.bishe.reader.modules.book.mapper.BookParagraphMapper;
import com.bishe.reader.modules.compile.client.PythonEngineClient;
import com.bishe.reader.modules.compile.client.PythonEngineClient.PyChapterRefreshPayload;
import com.bishe.reader.modules.compile.client.PythonEngineClient.PyCompileBookPayload;
import com.bishe.reader.modules.compile.dto.AiHealthDto;
import com.bishe.reader.modules.compile.dto.CompileAcceptedDto;
import com.bishe.reader.modules.compile.entity.ChapterCompileTaskEntity;
import com.bishe.reader.modules.compile.entity.CompileJobEntity;
import com.bishe.reader.modules.compile.mapper.ChapterCompileTaskMapper;
import com.bishe.reader.modules.compile.mapper.CompileJobMapper;
import com.bishe.reader.modules.dashboard.entity.BlockRewriteDiffEntity;
import com.bishe.reader.modules.dashboard.mapper.BlockRewriteDiffMapper;
import com.bishe.reader.modules.reading.entity.CritiqueCardEntity;
import com.bishe.reader.modules.reading.entity.InterpretationBlockEntity;
import com.bishe.reader.modules.reading.mapper.CritiqueCardMapper;
import com.bishe.reader.modules.reading.mapper.InterpretationBlockMapper;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.cache.Cache;
import org.springframework.cache.CacheManager;
import org.springframework.http.MediaType;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.web.servlet.MockMvc;

@SpringBootTest
@AutoConfigureMockMvc
@ActiveProfiles("test")
class BackendIntegrationTest {

    @Autowired private MockMvc mockMvc;
    @Autowired private JdbcTemplate jdbcTemplate;
    @Autowired private CacheManager cacheManager;
    @Autowired private BookMapper bookMapper;
    @Autowired private BookChapterMapper bookChapterMapper;
    @Autowired private BookParagraphMapper bookParagraphMapper;
    @Autowired private CompileJobMapper compileJobMapper;
    @Autowired private ChapterCompileTaskMapper chapterCompileTaskMapper;
    @Autowired private InterpretationBlockMapper interpretationBlockMapper;
    @Autowired private CritiqueCardMapper critiqueCardMapper;
    @Autowired private BlockRewriteDiffMapper blockRewriteDiffMapper;

    @MockBean private PythonEngineClient pythonEngineClient;

    @BeforeEach
    void cleanDbAndMocks() {
        reset(pythonEngineClient);
        for (String cacheName : cacheManager.getCacheNames()) {
            Cache c = cacheManager.getCache(cacheName);
            if (c != null) {
                c.clear();
            }
        }
        jdbcTemplate.execute("DELETE FROM book_concepts");
        jdbcTemplate.execute("DELETE FROM block_rewrite_diffs");
        jdbcTemplate.execute("DELETE FROM critique_cards");
        jdbcTemplate.execute("DELETE FROM interpretation_blocks");
        jdbcTemplate.execute("DELETE FROM chapter_compile_tasks");
        jdbcTemplate.execute("DELETE FROM compile_jobs");
        jdbcTemplate.execute("DELETE FROM book_paragraphs");
        jdbcTemplate.execute("DELETE FROM book_chapters");
        jdbcTemplate.execute("DELETE FROM books");
    }

    @Test
    void uploadValidationCoversValidAndRejectedCases() throws Exception {
        MockMultipartFile txt =
                new MockMultipartFile(
                        "file",
                        "../../nested/sample.txt",
                        "text/plain",
                        "Chapter 1\nDivision of labour improves productivity."
                                .getBytes(StandardCharsets.UTF_8));
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(txt)
                                .param("bookId", "DEMO_TXT")
                                .param("title", "测试图书")
                                .param("author", "Adam"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.bookId").value("demo_txt"))
                .andExpect(jsonPath("$.data.copyrightPolicy").value("RESTRICTED_SANDBOX"))
                .andExpect(jsonPath("$.data.hasSourceFile").value(true))
                .andExpect(jsonPath("$.data.completedChapterCount").value(0))
                .andExpect(jsonPath("$.data.sourcePath").doesNotExist());

        // DB 中应保存相对路径而非绝对路径
        BookEntity saved = bookMapper.selectList(null).get(0);
        assertThat(saved.getBookId()).isEqualTo("demo_txt");
        assertThat(saved.getSourcePath()).isEqualTo("demo_txt/source.txt");

        MockMultipartFile epub =
                new MockMultipartFile(
                        "file", "wealth.epub", "application/epub+zip", buildValidEpubBytes());
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(epub)
                                .param("bookId", "demo_epub")
                                .param("copyrightPolicy", "PUBLIC_DOMAIN"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.copyrightPolicy").value("PUBLIC_DOMAIN"))
                .andExpect(jsonPath("$.data.hasSourceFile").value(true));

        MockMultipartFile exe =
                new MockMultipartFile(
                        "file",
                        "malware.exe",
                        "application/octet-stream",
                        new byte[] {0x4D, 0x5A});
        mockMvc.perform(multipart("/api/v1/books/upload").file(exe).param("bookId", "bad_ext"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("UNSUPPORTED_FILE_TYPE"));

        MockMultipartFile fakeEpub =
                new MockMultipartFile(
                        "file",
                        "fake.epub",
                        "application/epub+zip",
                        "not a zip file".getBytes(StandardCharsets.UTF_8));
        mockMvc.perform(multipart("/api/v1/books/upload").file(fakeEpub).param("bookId", "bad_zip"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("INVALID_FILE_CONTENT"));

        MockMultipartFile traversal =
                new MockMultipartFile(
                        "file",
                        "ok.txt",
                        "text/plain",
                        "hello".getBytes(StandardCharsets.UTF_8));
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(traversal)
                                .param("bookId", "../evil"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("INVALID_BOOK_ID"));

        MockMultipartFile empty =
                new MockMultipartFile("file", "empty.txt", "text/plain", new byte[0]);
        mockMvc.perform(multipart("/api/v1/books/upload").file(empty).param("bookId", "empty_id"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("EMPTY_FILE"));
    }

    @Test
    void copyrightSandboxEnforcedCaseInsensitivelyAndCacheEvictedOnPolicyChange() throws Exception {
        seedRichBook("sb_book", "RESTRICTED_SANDBOX", "t_sb");
        seedRichBook("pd_book", "PUBLIC_DOMAIN", "t_pd");

        // RESTRICTED_SANDBOX: /paragraphs 403（大小写变体同样拦截）
        mockMvc.perform(get("/api/v1/books/SB_BOOK/chapters/1/paragraphs"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("COPYRIGHT_SANDBOX_RESTRICTED"));

        // RESTRICTED_SANDBOX: /preview fullText == null, shortQuote <= 100
        String restrictedQuote =
                mockMvc.perform(get("/api/v1/books/sb_book/paragraphs/c1s1p1/preview"))
                        .andExpect(status().isOk())
                        .andExpect(jsonPath("$.data.restricted").value(true))
                        .andExpect(jsonPath("$.data.fullText").value(nullValue()))
                        .andReturn()
                        .getResponse()
                        .getContentAsString();
        assertThat(restrictedQuote).doesNotContain("UNIQUE_FULL_TEXT_TAIL_MARKER");
        String sq =
                JsonColumns.readTree(restrictedQuote).path("data").path("shortQuote").asText();
        assertThat(sq.length()).isLessThanOrEqualTo(100);
        assertThat(sq).endsWith("…");

        // RESTRICTED_SANDBOX: /reading 验证严格 camelCase + 短引文 <= 100 + 新增章节导航字段
        String readingJson =
                mockMvc.perform(get("/api/v1/books/sb_book/chapters/1/reading"))
                        .andExpect(status().isOk())
                        .andExpect(jsonPath("$.data.restricted").value(true))
                        .andExpect(jsonPath("$.data.prevChapterNo").value(nullValue()))
                        .andExpect(jsonPath("$.data.nextChapterNo").value(nullValue()))
                        .andExpect(jsonPath("$.data.degradedBlockCount").value(1))
                        .andExpect(jsonPath("$.data.blocks[0].blockType").value("BOOK_CONTENT"))
                        .andExpect(jsonPath("$.data.blocks[0].recallLinks[0].anchorText").value("分工"))
                        .andExpect(jsonPath("$.data.blocks[0].recallLinks[0].targetChapterNo").value(1))
                        .andExpect(jsonPath("$.data.blocks[0].recallLinks[0].targetParaId").value("c1s1p1"))
                        .andExpect(jsonPath("$.data.blocks[0].recallLinks[0].anchor_text").doesNotExist())
                        .andExpect(jsonPath("$.data.critiqueCards[0].verdict").value("SUPPORTED"))
                        .andExpect(jsonPath("$.data.critiqueCards[0].argumentSkeleton.evidenceType").value("empirical"))
                        .andExpect(jsonPath("$.data.critiqueCards[0].argumentSkeleton.evidence_type").doesNotExist())
                        .andExpect(jsonPath("$.data.critiqueCards[0].evidences[0].evidenceId").value("e1"))
                        .andExpect(jsonPath("$.data.critiqueCards[0].evidences[0].relevanceScore").value(0.9))
                        .andExpect(jsonPath("$.data.critiqueCards[0].evidences[0].evidence_id").doesNotExist())
                        .andReturn()
                        .getResponse()
                        .getContentAsString();
        String blockQuote =
                JsonColumns.readTree(readingJson)
                        .path("data")
                        .path("blocks")
                        .get(0)
                        .path("shortQuotes")
                        .get(0)
                        .asText();
        assertThat(blockQuote.length()).isLessThanOrEqualTo(100);

        // P0-1 回归验证：用大写 PD_BOOK 读取 /preview 写入 Caffeine 缓存（含 fullText）
        mockMvc.perform(get("/api/v1/books/PD_BOOK/paragraphs/c1s1p1/preview"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.bookId").value("pd_book"))
                .andExpect(jsonPath("$.data.restricted").value(false))
                .andExpect(
                        jsonPath("$.data.fullText")
                                .value(containsString("UNIQUE_FULL_TEXT_TAIL_MARKER")));

        // 用小写 pd_book 降级为 RESTRICTED_SANDBOX，必须事务提交后驱逐缓存
        mockMvc.perform(
                        patch("/api/v1/books/pd_book/policy")
                                .contentType(MediaType.APPLICATION_JSON)
                                .content("{\"copyrightPolicy\":\"RESTRICTED_SANDBOX\"}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.copyrightPolicy").value("RESTRICTED_SANDBOX"));

        // 立刻再以大写 PD_BOOK 访问 /preview，绝不能读到旧缓存中的 fullText
        String afterFlip =
                mockMvc.perform(get("/api/v1/books/PD_BOOK/paragraphs/c1s1p1/preview"))
                        .andExpect(status().isOk())
                        .andExpect(jsonPath("$.data.restricted").value(true))
                        .andExpect(jsonPath("$.data.fullText").value(nullValue()))
                        .andReturn()
                        .getResponse()
                        .getContentAsString();
        assertThat(afterFlip).doesNotContain("UNIQUE_FULL_TEXT_TAIL_MARKER");

        mockMvc.perform(get("/api/v1/books/PD_BOOK/chapters/1/paragraphs"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("COPYRIGHT_SANDBOX_RESTRICTED"));
    }

    @Test
    void parsedEmptyChapterReturns404NotCachedAndInternalEvictClearsCache() throws Exception {
        seedRichBook("cache_book", "PUBLIC_DOMAIN", "task_done");

        // 第 2 章处于 PARSED 且无解读块：必须返回 404 READING_NOT_READY 且不被缓存
        ChapterCompileTaskEntity ch2 = new ChapterCompileTaskEntity();
        ch2.setTaskId("task_done");
        ch2.setBookId("cache_book");
        ch2.setChapterNo(2);
        ch2.setStatus("PARSED");
        ch2.setUpdatedAt(LocalDateTime.now(ZoneOffset.UTC));
        chapterCompileTaskMapper.insert(ch2);

        mockMvc.perform(get("/api/v1/books/cache_book/chapters/2/reading"))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("READING_NOT_READY"));

        // Python 随后完成第 2 章写入：不需驱逐缓存也应立即返回 200（证明 404 未被缓存）
        ch2.setStatus("COMPLETED");
        ch2.setFaithfulnessScore(0.96);
        ch2.setCompletenessScore(0.91);
        ch2.setUpdatedAt(LocalDateTime.now(ZoneOffset.UTC).plusSeconds(5));
        chapterCompileTaskMapper.updateById(ch2);

        InterpretationBlockEntity b2 = new InterpretationBlockEntity();
        b2.setTaskId("task_done");
        b2.setBookId("cache_book");
        b2.setChapterNo(2);
        b2.setSeqNo(1);
        b2.setBlockId("ch2_b1");
        b2.setBlockType("BOOK_CONTENT");
        b2.setContent("第二章解读初版");
        b2.setCitedParaIdsJson("[]");
        b2.setShortQuotesJson("[]");
        b2.setRecallLinksJson("[]");
        b2.setDegradedToQuote(false);
        b2.setRewriteRound(0);
        interpretationBlockMapper.insert(b2);

        mockMvc.perform(get("/api/v1/books/cache_book/chapters/2/reading"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.blocks[0].content").value("第二章解读初版"));

        // 模拟 Python 后台刷新更新了 DB 中的内容，先验证内部驱逐端点拒绝错误/缺失/非 ASCII 令牌
        b2.setContent("第二章解读刷新版");
        interpretationBlockMapper.updateById(b2);

        mockMvc.perform(post("/internal/v1/cache/evict/cache_book"))
                .andExpect(status().isUnauthorized())
                .andExpect(jsonPath("$.errorCode").value("UNAUTHORIZED"));

        mockMvc.perform(
                        post("/internal/v1/cache/evict/cache_book")
                                .header(RestClientConfig.INTERNAL_TOKEN_HEADER, "错误令牌"))
                .andExpect(status().isUnauthorized());

        mockMvc.perform(
                        post("/internal/v1/cache/evict/CACHE_BOOK")
                                .header(
                                        RestClientConfig.INTERNAL_TOKEN_HEADER,
                                        "test-token-placeholder"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.bookId").value("cache_book"))
                .andExpect(jsonPath("$.data.evicted").value(true));

        // 驱逐后再次读取立刻看到刷新版内容
        mockMvc.perform(get("/api/v1/books/cache_book/chapters/2/reading"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.blocks[0].content").value("第二章解读刷新版"));

        // 验证 GET /tasks/{taskId} 观测到终态时间戳变更时自动驱逐缓存
        b2.setContent("第二章终态轮询刷新版");
        interpretationBlockMapper.updateById(b2);
        CompileJobEntity job =
                compileJobMapper.selectList(null).stream()
                        .filter(j -> "task_done".equals(j.getTaskId()))
                        .findFirst()
                        .orElseThrow();
        job.setUpdatedAt(LocalDateTime.now(ZoneOffset.UTC).plusMinutes(1));
        compileJobMapper.updateById(job);

        mockMvc.perform(get("/api/v1/tasks/task_done")).andExpect(status().isOk());

        mockMvc.perform(get("/api/v1/books/cache_book/chapters/2/reading"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.blocks[0].content").value("第二章终态轮询刷新版"));
    }

    @Test
    void compileRefreshGuardsOwnershipSkipsFailedAndValidatesChapters() throws Exception {
        MockMultipartFile file =
                new MockMultipartFile(
                        "file",
                        "wn.txt",
                        "text/plain",
                        "Chapter 1\nThe greatest improvement.".getBytes(StandardCharsets.UTF_8));
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(file)
                                .param("bookId", "cmp_book")
                                .param("title", "国富论")
                                .param("copyrightPolicy", "PUBLIC_DOMAIN"))
                .andExpect(status().isOk());

        seedChapterArtifacts("cmp_book", "task_001");
        seedRichBook("other_book", "PUBLIC_DOMAIN", "task_other");

        // 模拟一条更新的 FAILED 任务：refresh 省略 taskId 时绝不能选中 FAILED 任务，应回退到 task_001
        CompileJobEntity failedJob = new CompileJobEntity();
        failedJob.setTaskId("task_failed");
        failedJob.setBookId("cmp_book");
        failedJob.setJobType("BOOK_COMPILE");
        failedJob.setStatus("FAILED");
        failedJob.setMode("offline");
        failedJob.setErrorMessage("simulated failure");
        failedJob.setCreatedAt(LocalDateTime.now(ZoneOffset.UTC).plusMinutes(5));
        failedJob.setUpdatedAt(LocalDateTime.now(ZoneOffset.UTC).plusMinutes(5));
        compileJobMapper.insert(failedJob);

        // 跨书 taskId 劫持防护 -> 409 TASK_OWNERSHIP_CONFLICT
        mockMvc.perform(
                        post("/api/v1/books/cmp_book/compile")
                                .contentType(MediaType.APPLICATION_JSON)
                                .content("{\"taskId\":\"task_other\"}"))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("TASK_OWNERSHIP_CONFLICT"));

        mockMvc.perform(
                        post("/api/v1/books/cmp_book/chapters/1/refresh")
                                .contentType(MediaType.APPLICATION_JSON)
                                .content("{\"taskId\":\"task_other\"}"))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("TASK_OWNERSHIP_CONFLICT"));

        // 空数组 chapters: [] 或含 null -> 400
        mockMvc.perform(
                        post("/api/v1/books/cmp_book/compile")
                                .contentType(MediaType.APPLICATION_JSON)
                                .content("{\"chapters\":[]}"))
                .andExpect(status().isBadRequest());

        mockMvc.perform(
                        post("/api/v1/books/cmp_book/compile")
                                .contentType(MediaType.APPLICATION_JSON)
                                .content("{\"chapters\":[null]}"))
                .andExpect(status().isBadRequest());

        when(pythonEngineClient.compileBook(any()))
                .thenReturn(
                        CompileAcceptedDto.builder()
                                .taskId("task_002")
                                .bookId("cmp_book")
                                .jobType("BOOK_COMPILE")
                                .status("QUEUED")
                                .build());

        mockMvc.perform(
                        post("/api/v1/books/cmp_book/compile")
                                .contentType(MediaType.APPLICATION_JSON)
                                .content(
                                        "{\"chapters\":[1],\"mode\":\"offline\",\"enableTrack2\":true}"))
                .andExpect(status().isAccepted())
                .andExpect(jsonPath("$.data.taskId").value("task_002"));

        ArgumentCaptor<PyCompileBookPayload> compileCaptor =
                ArgumentCaptor.forClass(PyCompileBookPayload.class);
        verify(pythonEngineClient, times(1)).compileBook(compileCaptor.capture());
        assertThat(compileCaptor.getValue().getSourcePath()).isEqualTo("cmp_book/source.txt");
        assertThat(compileCaptor.getValue().getCopyrightPolicy()).isEqualTo("PUBLIC_DOMAIN");

        when(pythonEngineClient.refreshChapter(any()))
                .thenReturn(
                        CompileAcceptedDto.builder()
                                .taskId("task_001")
                                .bookId("cmp_book")
                                .jobType("CHAPTER_REFRESH")
                                .status("QUEUED")
                                .chapterNo(1)
                                .build());

        mockMvc.perform(
                        post("/api/v1/books/cmp_book/chapters/1/refresh")
                                .contentType(MediaType.APPLICATION_JSON)
                                .content("{\"aggPromptVersion\":\"agg-v2\"}"))
                .andExpect(status().isAccepted())
                .andExpect(jsonPath("$.data.chapterNo").value(1));

        ArgumentCaptor<PyChapterRefreshPayload> refreshCaptor =
                ArgumentCaptor.forClass(PyChapterRefreshPayload.class);
        verify(pythonEngineClient, times(1)).refreshChapter(refreshCaptor.capture());
        assertThat(refreshCaptor.getValue().getTaskId()).isEqualTo("task_001");
        assertThat(refreshCaptor.getValue().getAggPromptVersion()).isEqualTo("agg-v2");

        // 活跃 RUNNING 任务时禁止修改版权策略 -> 409 BOOK_COMPILE_IN_PROGRESS
        CompileJobEntity runningJob = new CompileJobEntity();
        runningJob.setTaskId("task_running");
        runningJob.setBookId("cmp_book");
        runningJob.setJobType("BOOK_COMPILE");
        runningJob.setStatus("RUNNING");
        runningJob.setMode("offline");
        runningJob.setCreatedAt(LocalDateTime.now(ZoneOffset.UTC).plusMinutes(6));
        runningJob.setUpdatedAt(LocalDateTime.now(ZoneOffset.UTC).plusMinutes(6));
        compileJobMapper.insert(runningJob);

        mockMvc.perform(
                        patch("/api/v1/books/cmp_book/policy")
                                .contentType(MediaType.APPLICATION_JSON)
                                .content("{\"copyrightPolicy\":\"RESTRICTED_SANDBOX\"}"))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("BOOK_COMPILE_IN_PROGRESS"));

        // 409 busy 透传
        when(pythonEngineClient.compileBook(any()))
                .thenThrow(new BizException(ErrorCode.AI_ENGINE_BUSY, "busy"));
        mockMvc.perform(
                        post("/api/v1/books/cmp_book/compile")
                                .contentType(MediaType.APPLICATION_JSON)
                                .content("{}"))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("AI_ENGINE_BUSY"));

        // AI health proxy: 严格 camelCase 输出，绝不出现 snake_case 键
        when(pythonEngineClient.getHealth())
                .thenReturn(
                        AiHealthDto.builder()
                                .status("ok")
                                .dbDialect("mysql")
                                .dbOk(true)
                                .llmConfigured(false)
                                .llmGenModel("deepseek-flash")
                                .llmEvalModel("deepseek-flash")
                                .embeddingProvider("local_hash")
                                .activeJobs(0)
                                .build());
        mockMvc.perform(get("/api/v1/system/ai-health"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.dbOk").value(true))
                .andExpect(jsonPath("$.data.dbDialect").value("mysql"))
                .andExpect(jsonPath("$.data.embeddingProvider").value("local_hash"))
                .andExpect(jsonPath("$.data.activeJobs").value(0))
                .andExpect(jsonPath("$.data.db_ok").doesNotExist())
                .andExpect(jsonPath("$.data.embedding_provider").doesNotExist());

        // Task list limit 参数与 BookDetail errorMessage
        mockMvc.perform(get("/api/v1/books/cmp_book/tasks").param("limit", "1"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.length()").value(1));

        // Task monitor & telemetry aggregation
        mockMvc.perform(get("/api/v1/tasks/task_001"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.metrics.totalLlmCalls").value(2))
                .andExpect(jsonPath("$.data.metrics.fallbackCalls").value(1))
                .andExpect(jsonPath("$.data.metrics.fallbackRate").value(0.5))
                .andExpect(jsonPath("$.data.metrics.promptTokens").value(300))
                .andExpect(jsonPath("$.data.metrics.cacheHitTokens").value(50))
                .andExpect(jsonPath("$.data.metrics.completionTokens").value(120))
                .andExpect(jsonPath("$.data.metrics.degradedChapters").value(1));

        // Diff endpoint：存在任务返回 200，不存在任务返回 404 TASK_NOT_FOUND
        mockMvc.perform(get("/api/v1/tasks/task_001/chapters/1/diffs"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data[0].roundNo").value(1))
                .andExpect(jsonPath("$.data[0].blockId").value("ch1_b1"))
                .andExpect(jsonPath("$.data[0].targetedErrorTypes[0]").value("NUMBER_DATE_ERROR"))
                .andExpect(jsonPath("$.data[0].addedFactIds[0]").value("f_1"));

        mockMvc.perform(get("/api/v1/tasks/nonexistent_task/chapters/1/diffs"))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("TASK_NOT_FOUND"));

        // Dashboard metrics：即使最新任务为 FAILED/RUNNING，仍稳定选用最新 COMPLETED* 整书任务
        mockMvc.perform(get("/api/v1/dashboard/books/cmp_book/metrics"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.taskId").value("task_001"))
                .andExpect(jsonPath("$.data.copyrightPolicy").value("PUBLIC_DOMAIN"))
                .andExpect(
                        jsonPath("$.data.chapters[0].chapterTitle")
                                .value("Of the Division of Labour"))
                .andExpect(jsonPath("$.data.chapters[0].degradedBlockCount").value(1))
                .andExpect(jsonPath("$.data.verdictDistribution.SUPPORTED").value(1))
                .andExpect(jsonPath("$.data.verdictDistribution.DISPUTED").value(1))
                .andExpect(jsonPath("$.data.verdictDistribution.REFUTED").value(0))
                .andExpect(jsonPath("$.data.verdictDistribution.INSUFFICIENT").value(0))
                .andExpect(jsonPath("$.data.telemetrySummary.fallbackRate").value(0.5));
    }

    @Test
    void dashboardOverviewChaptersEnrichmentParagraphOrderCorsActuatorAndLegacyTaskWork()
            throws Exception {
        seedRichBook("ov_pd", "PUBLIC_DOMAIN", "t_ov_pd");
        seedRichBook("ov_sb", "RESTRICTED_SANDBOX", "t_ov_sb");

        // 添加额外段落验证按 section_no ASC, id ASC 排序（c1s1p2 排在 c1s1p10 之前）
        BookParagraphEntity p2 = new BookParagraphEntity();
        p2.setBookId("ov_pd");
        p2.setChapterNo(1);
        p2.setSectionNo(1);
        p2.setParaId("c1s1p2");
        p2.setText("Paragraph 2");
        p2.setCharLen(11);
        bookParagraphMapper.insert(p2);

        BookParagraphEntity p10 = new BookParagraphEntity();
        p10.setBookId("ov_pd");
        p10.setChapterNo(1);
        p10.setSectionNo(1);
        p10.setParaId("c1s1p10");
        p10.setText("Paragraph 10");
        p10.setCharLen(12);
        bookParagraphMapper.insert(p10);

        mockMvc.perform(get("/api/v1/books/ov_pd/chapters/1/paragraphs"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.paragraphs[0].paraId").value("c1s1p1"))
                .andExpect(jsonPath("$.data.paragraphs[1].paraId").value("c1s1p2"))
                .andExpect(jsonPath("$.data.paragraphs[2].paraId").value("c1s1p10"));

        // ChapterItemDto 新增字段
        mockMvc.perform(get("/api/v1/books/ov_pd/chapters"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data[0].hasReading").value(true))
                .andExpect(jsonPath("$.data[0].degradedBlockCount").value(1))
                .andExpect(jsonPath("$.data[0].critiqueCardCount").value(2));

        // BookSummaryDto completedChapterCount
        mockMvc.perform(get("/api/v1/books"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.length()").value(2))
                .andExpect(jsonPath("$.data[0].completedChapterCount").value(1));

        // GET /api/v1/dashboard/overview
        mockMvc.perform(get("/api/v1/dashboard/overview"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.totalBooks").value(2))
                .andExpect(jsonPath("$.data.publicDomainCount").value(1))
                .andExpect(jsonPath("$.data.restrictedSandboxCount").value(1))
                .andExpect(jsonPath("$.data.totalCompiledChapters").value(2))
                .andExpect(jsonPath("$.data.avgFaithfulnessScore").value(0.95))
                .andExpect(jsonPath("$.data.avgCompletenessScore").value(0.88))
                .andExpect(jsonPath("$.data.totalCritiqueCards").value(4))
                .andExpect(jsonPath("$.data.verdictDistribution.SUPPORTED").value(2))
                .andExpect(jsonPath("$.data.verdictDistribution.DISPUTED").value(2))
                .andExpect(jsonPath("$.data.totalLlmCalls").value(4))
                .andExpect(jsonPath("$.data.fallbackRate").value(0.5))
                .andExpect(jsonPath("$.data.totalEstimatedCostCny").value(0.004));

        // Legacy task 回退：非 COMPLETED 状态不得误报 COMPLETED
        ChapterCompileTaskEntity legacyParsed = new ChapterCompileTaskEntity();
        legacyParsed.setTaskId("legacy_parsed");
        legacyParsed.setBookId("ov_pd");
        legacyParsed.setChapterNo(2);
        legacyParsed.setStatus("PARSED");
        legacyParsed.setUpdatedAt(LocalDateTime.now(ZoneOffset.UTC));
        chapterCompileTaskMapper.insert(legacyParsed);

        mockMvc.perform(get("/api/v1/tasks/legacy_parsed"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.status").value("PARSED"))
                .andExpect(jsonPath("$.data.completedChapters").value(0));

        // CORS 局域网预检放行（Uni-app H5 LAN 调试）
        mockMvc.perform(
                        options("/api/v1/books")
                                .header("Origin", "http://192.168.1.88:5173")
                                .header("Access-Control-Request-Method", "GET"))
                .andExpect(status().isOk())
                .andExpect(
                        header().string("Access-Control-Allow-Origin", "http://192.168.1.88:5173"));

        // 406 Not Acceptable
        mockMvc.perform(get("/api/v1/books").accept(MediaType.APPLICATION_XML))
                .andExpect(status().isNotAcceptable())
                .andExpect(jsonPath("$.errorCode").value("NOT_ACCEPTABLE"));

        // Actuator 仅暴露 health,info，不暴露 metrics
        mockMvc.perform(get("/actuator/health")).andExpect(status().isOk());
        mockMvc.perform(get("/actuator/metrics")).andExpect(status().isNotFound());
    }

    static byte[] buildValidEpubBytes() throws IOException {
        ByteArrayOutputStream baos = new ByteArrayOutputStream();
        try (ZipOutputStream zos = new ZipOutputStream(baos)) {
            zos.putNextEntry(new ZipEntry("mimetype"));
            zos.write("application/epub+zip".getBytes(StandardCharsets.US_ASCII));
            zos.closeEntry();

            zos.putNextEntry(new ZipEntry("META-INF/container.xml"));
            zos.write(
                    "<?xml version=\"1.0\"?><container version=\"1.0\"/>"
                            .getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        return baos.toByteArray();
    }

    private void seedRichBook(String bookId, String policy, String taskId) {
        BookEntity book = new BookEntity();
        book.setBookId(bookId);
        book.setTitle("Test Book " + bookId);
        book.setAuthor("Author");
        book.setCopyrightPolicy(policy);
        book.setSourcePath("");
        book.setTotalChapters(1);
        book.setCreatedAt(LocalDateTime.now(ZoneOffset.UTC));
        bookMapper.insert(book);

        BookParagraphEntity p = new BookParagraphEntity();
        p.setBookId(bookId);
        p.setChapterNo(1);
        p.setSectionNo(1);
        p.setParaId("c1s1p1");
        String longPara =
                "The division of labour brings proportional increases in productivity. "
                        + "Repeated text ".repeat(15)
                        + "UNIQUE_FULL_TEXT_TAIL_MARKER";
        p.setText(longPara);
        p.setCharLen(longPara.length());
        bookParagraphMapper.insert(p);

        seedChapterArtifacts(bookId, taskId);
    }

    private void seedChapterArtifacts(String bookId, String taskId) {
        BookChapterEntity ch = new BookChapterEntity();
        ch.setBookId(bookId);
        ch.setChapterNo(1);
        ch.setChapterTitle("Of the Division of Labour");
        ch.setSectionCount(2);
        ch.setParaCount(10);
        ch.setCharCount(3500);
        bookChapterMapper.insert(ch);

        CompileJobEntity job = new CompileJobEntity();
        job.setTaskId(taskId);
        job.setBookId(bookId);
        job.setJobType("BOOK_COMPILE");
        job.setTargetChaptersJson("[1]");
        job.setStatus("COMPLETED_DEGRADED");
        job.setMode("offline");
        job.setEnableTrack2(true);
        job.setAggPromptVersion("agg-v1");
        job.setForceRecompute(false);
        job.setTotalChapters(1);
        job.setCompletedChapters(1);
        job.setCreatedAt(LocalDateTime.now(ZoneOffset.UTC));
        job.setUpdatedAt(LocalDateTime.now(ZoneOffset.UTC));
        compileJobMapper.insert(job);

        ChapterCompileTaskEntity task = new ChapterCompileTaskEntity();
        task.setTaskId(taskId);
        task.setBookId(bookId);
        task.setChapterNo(1);
        task.setStatus("COMPLETED_DEGRADED");
        task.setKeyParse("kp1");
        task.setKeyGen("kg1");
        task.setKeyEval("ke1");
        task.setKeyAgg("ka1");
        task.setFaithfulnessScore(0.95);
        task.setCompletenessScore(0.88);
        task.setConcisenessRatio(0.42);
        task.setRewriteRounds(1);
        task.setTokenUsageJson(
                "[{\"stage\":\"gen\",\"model\":\"deepseek-flash\",\"prompt_tokens\":200,\"cache_hit_tokens\":50,\"completion_tokens\":80,\"cost_cny\":0.0012,\"fallback_used\":false},"
                        + "{\"stage\":\"eval\",\"model\":\"sensenova\",\"prompt_tokens\":100,\"cache_hit_tokens\":0,\"completion_tokens\":40,\"cost_cny\":0.0008,\"fallback_used\":true}]");
        task.setElapsedMs(320L);
        task.setUpdatedAt(LocalDateTime.now(ZoneOffset.UTC));
        chapterCompileTaskMapper.insert(task);

        InterpretationBlockEntity b = new InterpretationBlockEntity();
        b.setTaskId(taskId);
        b.setBookId(bookId);
        b.setChapterNo(1);
        b.setSeqNo(1);
        b.setBlockId("ch1_b1");
        b.setBlockType("BOOK_CONTENT");
        b.setContent("解读正文：分工提升生产效率。");
        b.setCitedParaIdsJson("[\"c1s1p1\"]");
        b.setShortQuotesJson("[\"" + "Q".repeat(160) + "\"]");
        b.setRecallLinksJson(
                "[{\"anchor_text\":\"分工\",\"target_chapter_no\":1,\"target_para_id\":\"c1s1p1\",\"reason\":\"核心定义\"}]");
        b.setDegradedToQuote(true);
        b.setRewriteRound(1);
        interpretationBlockMapper.insert(b);

        CritiqueCardEntity c1 = new CritiqueCardEntity();
        c1.setTaskId(taskId);
        c1.setBookId(bookId);
        c1.setChapterNo(1);
        c1.setCardId("card_1");
        c1.setClaimText("Claim 1");
        c1.setSkeletonJson(
                "{\"premise\":\"P\",\"evidence_type\":\"empirical\",\"conclusion\":\"C\"}");
        c1.setVerdict("SUPPORTED");
        c1.setReasoning("权威证据支持。");
        c1.setEvidencesJson(
                "[{\"evidence_id\":\"e1\",\"source\":\"openalex\",\"title\":\"Paper\",\"url\":\"https://example.org/p\",\"snippet\":\"s\",\"relevance_score\":0.9}]");
        critiqueCardMapper.insert(c1);

        CritiqueCardEntity c2 = new CritiqueCardEntity();
        c2.setTaskId(taskId);
        c2.setBookId(bookId);
        c2.setChapterNo(1);
        c2.setCardId("card_2");
        c2.setClaimText("Claim 2");
        c2.setSkeletonJson(
                "{\"premise\":\"P2\",\"evidence_type\":\"historical\",\"conclusion\":\"C2\"}");
        c2.setVerdict("DISPUTED");
        c2.setReasoning("存在学术争议。");
        c2.setEvidencesJson("[]");
        critiqueCardMapper.insert(c2);

        BlockRewriteDiffEntity d = new BlockRewriteDiffEntity();
        d.setTaskId(taskId);
        d.setBookId(bookId);
        d.setChapterNo(1);
        d.setRoundNo(1);
        d.setBlockId("ch1_b1");
        d.setBeforeContent("old text");
        d.setAfterContent("new text");
        d.setUnifiedDiff("--- before\n+++ after\n-old text\n+new text");
        d.setTargetedErrorTypesJson("[\"NUMBER_DATE_ERROR\"]");
        d.setAddedFactIdsJson("[\"f_1\"]");
        d.setDegradedToQuote(false);
        d.setChanged(true);
        d.setCreatedAt(LocalDateTime.now(ZoneOffset.UTC));
        blockRewriteDiffMapper.insert(d);
    }
}
