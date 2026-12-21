package com.bishe.reader.modules;

import static org.assertj.core.api.Assertions.assertThat;
import static org.hamcrest.Matchers.matchesPattern;
import static org.hamcrest.Matchers.nullValue;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.multipart;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.options;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.bishe.reader.modules.book.entity.BookChapterEntity;
import com.bishe.reader.modules.book.entity.BookConceptEntity;
import com.bishe.reader.modules.book.entity.BookEntity;
import com.bishe.reader.modules.book.entity.BookParagraphEntity;
import com.bishe.reader.modules.book.mapper.BookChapterMapper;
import com.bishe.reader.modules.book.mapper.BookConceptMapper;
import com.bishe.reader.modules.book.mapper.BookMapper;
import com.bishe.reader.modules.book.mapper.BookParagraphMapper;
import com.bishe.reader.modules.compile.client.PythonEngineClient;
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
import java.util.stream.Collectors;
import java.util.stream.IntStream;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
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
class Phase4AuditRemediationIntegrationTest {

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
    @Autowired private BookConceptMapper bookConceptMapper;

    @MockBean private PythonEngineClient pythonEngineClient;

    @BeforeEach
    void resetAll() {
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
    void epubValidationRejectsZipBombOversizedMimetypeMissingContainerAndZipSlip()
            throws Exception {
        // 1. Zip Bomb：合法 mimetype + container.xml + 3MB 全零高压缩比条目 (>100:1)
        ByteArrayOutputStream bombOut = new ByteArrayOutputStream();
        try (ZipOutputStream zos = new ZipOutputStream(bombOut)) {
            writeZipEntry(zos, "mimetype", "application/epub+zip".getBytes(StandardCharsets.US_ASCII));
            writeZipEntry(
                    zos,
                    "META-INF/container.xml",
                    "<?xml version=\"1.0\"?><container version=\"1.0\"/>"
                            .getBytes(StandardCharsets.UTF_8));
            zos.putNextEntry(new ZipEntry("OEBPS/bomb.xml"));
            byte[] zeros = new byte[64 * 1024];
            for (int i = 0; i < 48; i++) { // 3 MiB uncompressed -> ~3 KiB compressed
                zos.write(zeros);
            }
            zos.closeEntry();
        }
        MockMultipartFile zipBomb =
                new MockMultipartFile(
                        "file", "bomb.epub", "application/epub+zip", bombOut.toByteArray());
        mockMvc.perform(multipart("/api/v1/books/upload").file(zipBomb).param("bookId", "bomb_1"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("INVALID_FILE_CONTENT"));

        // 2. Oversized mimetype (> 128 bytes)
        ByteArrayOutputStream bigMtOut = new ByteArrayOutputStream();
        try (ZipOutputStream zos = new ZipOutputStream(bigMtOut)) {
            String padded = "application/epub+zip" + " ".repeat(256);
            writeZipEntry(zos, "mimetype", padded.getBytes(StandardCharsets.US_ASCII));
            writeZipEntry(
                    zos,
                    "META-INF/container.xml",
                    "<container/>".getBytes(StandardCharsets.UTF_8));
        }
        MockMultipartFile oversizedMimetype =
                new MockMultipartFile(
                        "file", "bigmt.epub", "application/epub+zip", bigMtOut.toByteArray());
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(oversizedMimetype)
                                .param("bookId", "big_mt"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("INVALID_FILE_CONTENT"));

        // 3. mimetype-only（缺少 META-INF/container.xml）
        ByteArrayOutputStream mtOnlyOut = new ByteArrayOutputStream();
        try (ZipOutputStream zos = new ZipOutputStream(mtOnlyOut)) {
            writeZipEntry(zos, "mimetype", "application/epub+zip".getBytes(StandardCharsets.US_ASCII));
        }
        MockMultipartFile mtOnly =
                new MockMultipartFile(
                        "file", "mtonly.epub", "application/epub+zip", mtOnlyOut.toByteArray());
        mockMvc.perform(multipart("/api/v1/books/upload").file(mtOnly).param("bookId", "mt_only"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("INVALID_FILE_CONTENT"));

        // 4. Zip-Slip (../evil.xml)
        ByteArrayOutputStream slipOut = new ByteArrayOutputStream();
        try (ZipOutputStream zos = new ZipOutputStream(slipOut)) {
            writeZipEntry(zos, "mimetype", "application/epub+zip".getBytes(StandardCharsets.US_ASCII));
            writeZipEntry(
                    zos,
                    "META-INF/container.xml",
                    "<container/>".getBytes(StandardCharsets.UTF_8));
            writeZipEntry(zos, "../evil.xml", "<evil/>".getBytes(StandardCharsets.UTF_8));
        }
        MockMultipartFile zipSlip =
                new MockMultipartFile(
                        "file", "slip.epub", "application/epub+zip", slipOut.toByteArray());
        mockMvc.perform(multipart("/api/v1/books/upload").file(zipSlip).param("bookId", "zip_slip"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("INVALID_FILE_CONTENT"));
    }

    @Test
    void overwriteUploadCascadeDeletesAllEightChildTablesAndInvalidatesOldTask() throws Exception {
        MockMultipartFile first =
                new MockMultipartFile(
                        "file",
                        "v1.txt",
                        "text/plain",
                        "Chapter 1\nFirst version.".getBytes(StandardCharsets.UTF_8));
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(first)
                                .param("bookId", "ov8_book")
                                .param("title", "V1"))
                .andExpect(status().isOk());

        seedAllEightChildTables("ov8_book", "t_ov8_old");

        mockMvc.perform(get("/api/v1/tasks/t_ov8_old")).andExpect(status().isOk());

        MockMultipartFile second =
                new MockMultipartFile(
                        "file",
                        "v2.epub",
                        "application/epub+zip",
                        BackendIntegrationTest.buildValidEpubBytes());
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(second)
                                .param("bookId", "ov8_book")
                                .param("overwrite", "true")
                                .param("title", "V2"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.title").value("V2"))
                .andExpect(jsonPath("$.data.completedChapterCount").value(0))
                .andExpect(jsonPath("$.data.latestTaskId").value(nullValue()));

        // 全部 8 张子表均已清空
        assertThat(bookChapterMapper.selectCount(null)).isZero();
        assertThat(bookParagraphMapper.selectCount(null)).isZero();
        assertThat(compileJobMapper.selectCount(null)).isZero();
        assertThat(chapterCompileTaskMapper.selectCount(null)).isZero();
        assertThat(interpretationBlockMapper.selectCount(null)).isZero();
        assertThat(critiqueCardMapper.selectCount(null)).isZero();
        assertThat(blockRewriteDiffMapper.selectCount(null)).isZero();
        assertThat(bookConceptMapper.selectCount(null)).isZero();

        // 跨层契约：旧 taskId 返回 404 TASK_NOT_FOUND
        mockMvc.perform(get("/api/v1/tasks/t_ov8_old"))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("TASK_NOT_FOUND"));
    }

    @Test
    void corsAllowsRfc1918172RangeAndRejectsPublic172Range() throws Exception {
        mockMvc.perform(
                        options("/api/v1/books")
                                .header("Origin", "http://172.16.10.2:5174")
                                .header("Access-Control-Request-Method", "GET"))
                .andExpect(status().isOk())
                .andExpect(
                        header().string("Access-Control-Allow-Origin", "http://172.16.10.2:5174"));

        mockMvc.perform(
                        options("/api/v1/books")
                                .header("Origin", "http://172.31.255.1:5174")
                                .header("Access-Control-Request-Method", "GET"))
                .andExpect(status().isOk())
                .andExpect(
                        header().string("Access-Control-Allow-Origin", "http://172.31.255.1:5174"));

        mockMvc.perform(
                        options("/api/v1/books")
                                .header("Origin", "http://172.1.10.2:5174")
                                .header("Access-Control-Request-Method", "GET"))
                .andExpect(status().isForbidden())
                .andExpect(header().doesNotExist("Access-Control-Allow-Origin"));

        mockMvc.perform(
                        options("/api/v1/books")
                                .header("Origin", "http://172.32.0.1:5174")
                                .header("Access-Control-Request-Method", "GET"))
                .andExpect(status().isForbidden())
                .andExpect(header().doesNotExist("Access-Control-Allow-Origin"));
    }

    @Test
    void serializedLocalDateTimeFieldsCarryExplicitUtcZSuffix() throws Exception {
        seedBook("utc_book", "PUBLIC_DOMAIN");
        seedAllEightChildTables("utc_book", "t_utc_1");

        String utcPattern = "^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z$";
        mockMvc.perform(get("/api/v1/books/utc_book"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.createdAt", matchesPattern(utcPattern)))
                .andExpect(jsonPath("$.data.latestTask.updatedAt", matchesPattern(utcPattern)));

        mockMvc.perform(get("/api/v1/tasks/t_utc_1"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.createdAt", matchesPattern(utcPattern)))
                .andExpect(jsonPath("$.data.updatedAt", matchesPattern(utcPattern)))
                .andExpect(jsonPath("$.data.chapters[0].updatedAt", matchesPattern(utcPattern)));
    }

    @Test
    void securityHeadersAndNoStoreCacheControlAppliedCorrectly() throws Exception {
        seedBook("hdr_book", "PUBLIC_DOMAIN");
        seedAllEightChildTables("hdr_book", "t_hdr_1");

        mockMvc.perform(get("/api/v1/books/hdr_book/chapters/1/reading"))
                .andExpect(status().isOk())
                .andExpect(header().string("X-Content-Type-Options", "nosniff"))
                .andExpect(header().string("X-Frame-Options", "DENY"))
                .andExpect(header().string("Referrer-Policy", "no-referrer"))
                .andExpect(header().string("Cache-Control", "no-store"));

        mockMvc.perform(get("/api/v1/books/hdr_book/paragraphs/c1s1p1/preview"))
                .andExpect(status().isOk())
                .andExpect(header().string("X-Content-Type-Options", "nosniff"))
                .andExpect(header().string("Cache-Control", "no-store"));

        mockMvc.perform(get("/api/v1/books/hdr_book/chapters/1/paragraphs"))
                .andExpect(status().isOk())
                .andExpect(header().string("X-Content-Type-Options", "nosniff"))
                .andExpect(header().string("Cache-Control", "no-store"));

        mockMvc.perform(get("/api/v1/books"))
                .andExpect(status().isOk())
                .andExpect(header().string("X-Content-Type-Options", "nosniff"))
                .andExpect(header().string("X-Frame-Options", "DENY"))
                .andExpect(header().string("Referrer-Policy", "no-referrer"));
    }

    @Test
    void dashboardBookMetricsRejectsCrossBookTaskIdWith409() throws Exception {
        seedBook("book_alpha", "PUBLIC_DOMAIN");
        seedAllEightChildTables("book_alpha", "task_alpha");
        seedBook("book_beta", "PUBLIC_DOMAIN");
        seedAllEightChildTables("book_beta", "task_beta");

        mockMvc.perform(
                        get("/api/v1/dashboard/books/book_alpha/metrics")
                                .param("taskId", "task_beta"))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("TASK_OWNERSHIP_CONFLICT"));

        mockMvc.perform(
                        get("/api/v1/dashboard/books/book_alpha/metrics")
                                .param("taskId", "task_alpha"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.taskId").value("task_alpha"));
    }

    @Test
    void readingNavigationSkipsUncompiledChaptersAndCompileRejectsOversizedChaptersList()
            throws Exception {
        seedBook("nav_book", "PUBLIC_DOMAIN");
        seedAllEightChildTables("nav_book", "t_nav_1");

        // 第 2 章仅 PARSED（无解读块），第 3 章已 COMPLETED 且有解读块
        BookChapterEntity ch2 = new BookChapterEntity();
        ch2.setBookId("nav_book");
        ch2.setChapterNo(2);
        ch2.setChapterTitle("Chapter 2 Uncompiled");
        bookChapterMapper.insert(ch2);

        ChapterCompileTaskEntity ch2Task = new ChapterCompileTaskEntity();
        ch2Task.setTaskId("t_nav_1");
        ch2Task.setBookId("nav_book");
        ch2Task.setChapterNo(2);
        ch2Task.setStatus("PARSED");
        ch2Task.setUpdatedAt(LocalDateTime.now(ZoneOffset.UTC));
        chapterCompileTaskMapper.insert(ch2Task);

        BookChapterEntity ch3 = new BookChapterEntity();
        ch3.setBookId("nav_book");
        ch3.setChapterNo(3);
        ch3.setChapterTitle("Chapter 3 Compiled");
        bookChapterMapper.insert(ch3);

        ChapterCompileTaskEntity ch3Task = new ChapterCompileTaskEntity();
        ch3Task.setTaskId("t_nav_1");
        ch3Task.setBookId("nav_book");
        ch3Task.setChapterNo(3);
        ch3Task.setStatus("COMPLETED");
        ch3Task.setUpdatedAt(LocalDateTime.now(ZoneOffset.UTC));
        chapterCompileTaskMapper.insert(ch3Task);

        InterpretationBlockEntity ch3Block = new InterpretationBlockEntity();
        ch3Block.setTaskId("t_nav_1");
        ch3Block.setBookId("nav_book");
        ch3Block.setChapterNo(3);
        ch3Block.setSeqNo(1);
        ch3Block.setBlockId("ch3_b1");
        ch3Block.setBlockType("BOOK_CONTENT");
        ch3Block.setContent("第三章解读内容。");
        ch3Block.setCitedParaIdsJson("[]");
        ch3Block.setShortQuotesJson("[]");
        ch3Block.setRecallLinksJson("[]");
        ch3Block.setDegradedToQuote(false);
        ch3Block.setRewriteRound(0);
        interpretationBlockMapper.insert(ch3Block);

        // 第 1 章的 nextChapterNo 必须跳过未编译的第 2 章直达第 3 章
        mockMvc.perform(get("/api/v1/books/nav_book/chapters/1/reading"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.prevChapterNo").value(nullValue()))
                .andExpect(jsonPath("$.data.nextChapterNo").value(3));

        mockMvc.perform(get("/api/v1/books/nav_book/chapters/3/reading"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.prevChapterNo").value(1))
                .andExpect(jsonPath("$.data.nextChapterNo").value(nullValue()));

        // CompileBookRequest.chapters > 500 -> 400 BAD_REQUEST
        String tooManyChapters =
                IntStream.rangeClosed(1, 501)
                        .mapToObj(Integer::toString)
                        .collect(Collectors.joining(",", "{\"chapters\":[", "]}"));
        mockMvc.perform(
                        post("/api/v1/books/nav_book/compile")
                                .contentType(MediaType.APPLICATION_JSON)
                                .content(tooManyChapters))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("BAD_REQUEST"));
    }

    private void seedBook(String bookId, String policy) {
        BookEntity book = new BookEntity();
        book.setBookId(bookId);
        book.setTitle("Title " + bookId);
        book.setAuthor("Author");
        book.setCopyrightPolicy(policy);
        book.setSourcePath("");
        book.setTotalChapters(1);
        book.setCreatedAt(LocalDateTime.now(ZoneOffset.UTC));
        bookMapper.insert(book);
    }

    private void seedAllEightChildTables(String bookId, String taskId) {
        LocalDateTime now = LocalDateTime.now(ZoneOffset.UTC);

        BookChapterEntity ch = new BookChapterEntity();
        ch.setBookId(bookId);
        ch.setChapterNo(1);
        ch.setChapterTitle("Chapter 1");
        ch.setSectionCount(1);
        ch.setParaCount(1);
        ch.setCharCount(120);
        bookChapterMapper.insert(ch);

        BookParagraphEntity p = new BookParagraphEntity();
        p.setBookId(bookId);
        p.setChapterNo(1);
        p.setSectionNo(1);
        p.setParaId("c1s1p1");
        p.setText("Sample paragraph text for audit verification.");
        p.setCharLen(45);
        bookParagraphMapper.insert(p);

        CompileJobEntity job = new CompileJobEntity();
        job.setTaskId(taskId);
        job.setBookId(bookId);
        job.setJobType("BOOK_COMPILE");
        job.setTargetChaptersJson("[1]");
        job.setStatus("COMPLETED");
        job.setMode("offline");
        job.setEnableTrack2(true);
        job.setAggPromptVersion("v1");
        job.setForceRecompute(false);
        job.setTotalChapters(1);
        job.setCompletedChapters(1);
        job.setCreatedAt(now);
        job.setUpdatedAt(now);
        compileJobMapper.insert(job);

        ChapterCompileTaskEntity task = new ChapterCompileTaskEntity();
        task.setTaskId(taskId);
        task.setBookId(bookId);
        task.setChapterNo(1);
        task.setStatus("COMPLETED");
        task.setFaithfulnessScore(0.95);
        task.setCompletenessScore(0.90);
        task.setConcisenessRatio(0.45);
        task.setRewriteRounds(0);
        task.setElapsedMs(100L);
        task.setUpdatedAt(now);
        chapterCompileTaskMapper.insert(task);

        InterpretationBlockEntity block = new InterpretationBlockEntity();
        block.setTaskId(taskId);
        block.setBookId(bookId);
        block.setChapterNo(1);
        block.setSeqNo(1);
        block.setBlockId("ch1_b1");
        block.setBlockType("BOOK_CONTENT");
        block.setContent("第一章解读内容。");
        block.setCitedParaIdsJson("[\"c1s1p1\"]");
        block.setShortQuotesJson("[\"Sample quote\"]");
        block.setRecallLinksJson("[]");
        block.setDegradedToQuote(false);
        block.setRewriteRound(0);
        interpretationBlockMapper.insert(block);

        CritiqueCardEntity card = new CritiqueCardEntity();
        card.setTaskId(taskId);
        card.setBookId(bookId);
        card.setChapterNo(1);
        card.setCardId("card_1");
        card.setClaimText("Claim");
        card.setSkeletonJson("{\"premise\":\"P\",\"evidence_type\":\"empirical\",\"conclusion\":\"C\"}");
        card.setVerdict("SUPPORTED");
        card.setReasoning("Supported.");
        card.setEvidencesJson("[]");
        critiqueCardMapper.insert(card);

        BlockRewriteDiffEntity diff = new BlockRewriteDiffEntity();
        diff.setTaskId(taskId);
        diff.setBookId(bookId);
        diff.setChapterNo(1);
        diff.setRoundNo(1);
        diff.setBlockId("ch1_b1");
        diff.setBeforeContent("old");
        diff.setAfterContent("new");
        diff.setUnifiedDiff("--- old\n+++ new");
        diff.setTargetedErrorTypesJson("[]");
        diff.setAddedFactIdsJson("[]");
        diff.setDegradedToQuote(false);
        diff.setChanged(true);
        diff.setCreatedAt(now);
        blockRewriteDiffMapper.insert(diff);

        BookConceptEntity concept = new BookConceptEntity();
        concept.setTaskId(taskId);
        concept.setBookId(bookId);
        concept.setSeqNo(1);
        concept.setConcept("Division of Labor");
        concept.setAliasesJson("[\"分工\"]");
        concept.setFirstChapterNo(1);
        concept.setFirstParaId("c1s1p1");
        concept.setBriefDef("Specialization improves output.");
        concept.setCreatedAt(now);
        bookConceptMapper.insert(concept);
    }

    private static void writeZipEntry(ZipOutputStream zos, String name, byte[] data)
            throws IOException {
        zos.putNextEntry(new ZipEntry(name));
        zos.write(data);
        zos.closeEntry();
    }
}
