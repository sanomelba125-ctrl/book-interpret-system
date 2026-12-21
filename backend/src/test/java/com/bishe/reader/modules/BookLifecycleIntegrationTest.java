package com.bishe.reader.modules;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.delete;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.multipart;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.options;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.patch;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.bishe.reader.common.config.AppProperties;
import com.bishe.reader.modules.book.entity.BookChapterEntity;
import com.bishe.reader.modules.book.entity.BookConceptEntity;
import com.bishe.reader.modules.book.mapper.BookChapterMapper;
import com.bishe.reader.modules.book.mapper.BookConceptMapper;
import com.bishe.reader.modules.compile.client.PythonEngineClient;
import com.bishe.reader.modules.compile.entity.CompileJobEntity;
import com.bishe.reader.modules.compile.mapper.CompileJobMapper;
import java.io.ByteArrayOutputStream;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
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
class BookLifecycleIntegrationTest {

    @Autowired private MockMvc mockMvc;
    @Autowired private JdbcTemplate jdbcTemplate;
    @Autowired private CacheManager cacheManager;
    @Autowired private AppProperties appProperties;
    @Autowired private BookChapterMapper bookChapterMapper;
    @Autowired private BookConceptMapper bookConceptMapper;
    @Autowired private CompileJobMapper compileJobMapper;

    @MockBean private PythonEngineClient pythonEngineClient;

    @BeforeEach
    void resetState() {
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
    void uploadOverwritePatchAndDeleteLifecycleWorksEndToEnd() throws Exception {
        MockMultipartFile txt =
                new MockMultipartFile(
                        "file",
                        "life.txt",
                        "text/plain",
                        "Chapter 1\nOriginal text.".getBytes(StandardCharsets.UTF_8));
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(txt)
                                .param("bookId", "life_book")
                                .param("title", "初始书名")
                                .param("author", "作者甲"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.bookId").value("life_book"));

        Path uploadRoot =
                Path.of(appProperties.getStorage().getUploadDir()).toAbsolutePath().normalize();
        Path bookDir = uploadRoot.resolve("life_book");
        assertThat(Files.isRegularFile(bookDir.resolve("source.txt"))).isTrue();

        // 默认 overwrite=false 拒绝重复上传 -> 409 BOOK_ALREADY_EXISTS
        mockMvc.perform(multipart("/api/v1/books/upload").file(txt).param("bookId", "life_book"))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("BOOK_ALREADY_EXISTS"));

        // 插入旧章节与旧概念，验证 overwrite=true 切换 .txt -> .epub 后清理旧文件并重置章节与概念元数据
        BookChapterEntity oldCh = new BookChapterEntity();
        oldCh.setBookId("life_book");
        oldCh.setChapterNo(1);
        oldCh.setChapterTitle("Old Chapter");
        bookChapterMapper.insert(oldCh);

        BookConceptEntity oldConcept = new BookConceptEntity();
        oldConcept.setTaskId("t_life_old");
        oldConcept.setBookId("life_book");
        oldConcept.setSeqNo(1);
        oldConcept.setConcept("Stale Concept");
        oldConcept.setAliasesJson("[\"旧概念\"]");
        oldConcept.setFirstChapterNo(1);
        oldConcept.setFirstParaId("c1_s1_p1");
        oldConcept.setBriefDef("覆盖前遗留的旧概念");
        oldConcept.setCreatedAt(LocalDateTime.now(ZoneOffset.UTC));
        bookConceptMapper.insert(oldConcept);

        MockMultipartFile epub =
                new MockMultipartFile(
                        "file",
                        "life.epub",
                        "application/epub+zip",
                        BackendIntegrationTest.buildValidEpubBytes());
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(epub)
                                .param("bookId", "life_book")
                                .param("overwrite", "true")
                                .param("title", "覆盖书名"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.title").value("覆盖书名"))
                .andExpect(jsonPath("$.data.totalChapters").value(0));

        assertThat(Files.isRegularFile(bookDir.resolve("source.epub"))).isTrue();
        assertThat(Files.exists(bookDir.resolve("source.txt"))).isFalse();
        assertThat(bookChapterMapper.selectCount(null)).isZero();
        assertThat(bookConceptMapper.selectCount(null)).isZero();

        // PATCH /api/v1/books/{bookId} 更新标题与作者
        mockMvc.perform(
                        patch("/api/v1/books/life_book")
                                .contentType(MediaType.APPLICATION_JSON)
                                .content("{\"title\":\"修订书名\",\"author\":\"作者乙\"}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.title").value("修订书名"))
                .andExpect(jsonPath("$.data.author").value("作者乙"));

        mockMvc.perform(
                        patch("/api/v1/books/life_book")
                                .contentType(MediaType.APPLICATION_JSON)
                                .content("{\"title\":\"   \"}"))
                .andExpect(status().isBadRequest());

        // 活跃任务存在时禁止 DELETE -> 409 BOOK_COMPILE_IN_PROGRESS
        CompileJobEntity activeJob = new CompileJobEntity();
        activeJob.setTaskId("t_life_active");
        activeJob.setBookId("life_book");
        activeJob.setJobType("BOOK_COMPILE");
        activeJob.setStatus("RUNNING");
        activeJob.setMode("offline");
        activeJob.setCreatedAt(LocalDateTime.now(ZoneOffset.UTC));
        activeJob.setUpdatedAt(LocalDateTime.now(ZoneOffset.UTC));
        compileJobMapper.insert(activeJob);

        mockMvc.perform(delete("/api/v1/books/life_book"))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("BOOK_COMPILE_IN_PROGRESS"));

        // 任务完成后 DELETE 级联清理 DB 与上传目录
        activeJob.setStatus("COMPLETED");
        compileJobMapper.updateById(activeJob);

        mockMvc.perform(delete("/api/v1/books/life_book"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.bookId").value("life_book"))
                .andExpect(jsonPath("$.data.deleted").value(true));

        assertThat(Files.exists(bookDir)).isFalse();
        mockMvc.perform(get("/api/v1/books/life_book"))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("BOOK_NOT_FOUND"));
    }

    @Test
    void epubStructureAndTxtEncodingValidationHardened() throws Exception {
        // 仅 8 字节伪造 ZIP 头 -> 400
        MockMultipartFile truncatedZip =
                new MockMultipartFile(
                        "file",
                        "trunc.epub",
                        "application/epub+zip",
                        new byte[] {0x50, 0x4B, 0x03, 0x04, 0x14, 0x00, 0x00, 0x00});
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(truncatedZip)
                                .param("bookId", "trunc_epub"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("INVALID_FILE_CONTENT"));

        // 普通 ZIP（如 .docx/.jar，缺少 mimetype 和 META-INF/container.xml）-> 400
        ByteArrayOutputStream plainZip = new ByteArrayOutputStream();
        try (ZipOutputStream zos = new ZipOutputStream(plainZip)) {
            zos.putNextEntry(new ZipEntry("word/document.xml"));
            zos.write("<doc/>".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        MockMultipartFile nonEpubZip =
                new MockMultipartFile(
                        "file", "fake.epub", "application/epub+zip", plainZip.toByteArray());
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(nonEpubZip)
                                .param("bookId", "non_epub_zip"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("INVALID_FILE_CONTENT"));

        // UTF-16 LE（含 BOM FF FE）TXT -> 200 接受
        ByteArrayOutputStream utf16Le = new ByteArrayOutputStream();
        utf16Le.write(0xFF);
        utf16Le.write(0xFE);
        utf16Le.write("第一章 劳动分工\n内容正文。".getBytes(StandardCharsets.UTF_16LE));
        MockMultipartFile utf16File =
                new MockMultipartFile("file", "utf16.txt", "text/plain", utf16Le.toByteArray());
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(utf16File)
                                .param("bookId", "utf16_book"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.bookId").value("utf16_book"));

        // GBK TXT -> 200 接受
        MockMultipartFile gbkFile =
                new MockMultipartFile(
                        "file",
                        "gbk.txt",
                        "text/plain",
                        "第一章 国富论中文测试".getBytes(Charset.forName("GBK")));
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(gbkFile)
                                .param("bookId", "gbk_book"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.bookId").value("gbk_book"));

        // ELF / PDF / PNG / 无 BOM 含 NUL 字节伪装 .txt -> 400 拒绝
        MockMultipartFile elfTxt =
                new MockMultipartFile(
                        "file",
                        "elf.txt",
                        "text/plain",
                        new byte[] {0x7F, 0x45, 0x4C, 0x46, 0x02, 0x01});
        mockMvc.perform(multipart("/api/v1/books/upload").file(elfTxt).param("bookId", "elf_txt"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("INVALID_FILE_CONTENT"));

        MockMultipartFile pdfTxt =
                new MockMultipartFile(
                        "file",
                        "doc.txt",
                        "text/plain",
                        "%PDF-1.7\nbody".getBytes(StandardCharsets.US_ASCII));
        mockMvc.perform(multipart("/api/v1/books/upload").file(pdfTxt).param("bookId", "pdf_txt"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("INVALID_FILE_CONTENT"));

        MockMultipartFile nulTxt =
                new MockMultipartFile(
                        "file",
                        "nul.txt",
                        "text/plain",
                        new byte[] {'h', 'e', 'l', 'l', 'o', 0x00, '!'});
        mockMvc.perform(multipart("/api/v1/books/upload").file(nulTxt).param("bookId", "nul_txt"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("INVALID_FILE_CONTENT"));
    }

    @Test
    void bookConceptsEndpointAndDeleteCascadeWork() throws Exception {
        MockMultipartFile txtA =
                new MockMultipartFile(
                        "file",
                        "book_a.txt",
                        "text/plain",
                        "Chapter 1\nDivision of labor.".getBytes(StandardCharsets.UTF_8));
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(txtA)
                                .param("bookId", "concept_a")
                                .param("title", "概念测试书A")
                                .param("copyrightPolicy", "RESTRICTED_SANDBOX"))
                .andExpect(status().isOk());

        MockMultipartFile txtB =
                new MockMultipartFile(
                        "file",
                        "book_b.txt",
                        "text/plain",
                        "Chapter 1\nAnother book.".getBytes(StandardCharsets.UTF_8));
        mockMvc.perform(
                        multipart("/api/v1/books/upload")
                                .file(txtB)
                                .param("bookId", "concept_b")
                                .param("title", "概念测试书B")
                                .param("copyrightPolicy", "PUBLIC_DOMAIN"))
                .andExpect(status().isOk());

        // 书存在但无概念 -> 200 空列表
        mockMvc.perform(get("/api/v1/books/concept_a/concepts"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.bookId").value("concept_a"))
                .andExpect(jsonPath("$.data.copyrightPolicy").value("RESTRICTED_SANDBOX"))
                .andExpect(jsonPath("$.data.totalCount").value(0))
                .andExpect(jsonPath("$.data.concepts").isArray());

        // 不存在的书 -> 404
        mockMvc.perform(get("/api/v1/books/no_such_book/concepts"))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("BOOK_NOT_FOUND"));

        LocalDateTime now = LocalDateTime.now(ZoneOffset.UTC);
        BookConceptEntity c2 = new BookConceptEntity();
        c2.setTaskId("t_concept_a");
        c2.setBookId("concept_a");
        c2.setSeqNo(2);
        c2.setConcept("Invisible Hand");
        c2.setAliasesJson("[\"看不见的手\"]");
        c2.setFirstChapterNo(2);
        c2.setFirstParaId("c2_s1_p1");
        c2.setBriefDef("市场自发调节机制");
        c2.setCreatedAt(now);
        bookConceptMapper.insert(c2);

        BookConceptEntity c1 = new BookConceptEntity();
        c1.setTaskId("t_concept_a");
        c1.setBookId("concept_a");
        c1.setSeqNo(1);
        c1.setConcept("Division of Labor");
        c1.setAliasesJson("[\"劳动分工\",\"分工\"]");
        c1.setFirstChapterNo(1);
        c1.setFirstParaId("c1_s1_p1");
        c1.setBriefDef("按工序专业化提升效率");
        c1.setCreatedAt(now);
        bookConceptMapper.insert(c1);

        // 清理前一次空缓存后验证排序与 aliases 解析（同时验证大小写无关路由规范化）
        Cache conceptsCache = cacheManager.getCache("bookConcepts");
        if (conceptsCache != null) {
            conceptsCache.clear();
        }
        mockMvc.perform(get("/api/v1/books/CONCEPT_A/concepts"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.bookId").value("concept_a"))
                .andExpect(jsonPath("$.data.taskId").value("t_concept_a"))
                .andExpect(jsonPath("$.data.totalCount").value(2))
                .andExpect(jsonPath("$.data.concepts[0].concept").value("Division of Labor"))
                .andExpect(jsonPath("$.data.concepts[0].aliases[0]").value("劳动分工"))
                .andExpect(jsonPath("$.data.concepts[0].firstChapterNo").value(1))
                .andExpect(jsonPath("$.data.concepts[1].concept").value("Invisible Hand"))
                .andExpect(jsonPath("$.data.concepts[1].firstChapterNo").value(2));

        // 跨书 taskId 访问拦截 -> 409 TASK_OWNERSHIP_CONFLICT
        mockMvc.perform(get("/api/v1/books/concept_b/concepts").param("taskId", "t_concept_a"))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("TASK_OWNERSHIP_CONFLICT"));

        // 删除图书后级联清空 book_concepts 并驱逐 Caffeine 缓存
        mockMvc.perform(delete("/api/v1/books/concept_a")).andExpect(status().isOk());
        assertThat(bookConceptMapper.selectCount(null)).isZero();
        mockMvc.perform(get("/api/v1/books/concept_a/concepts"))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("BOOK_NOT_FOUND"));
    }

    @Test
    void corsAllows172MobileHotspotOrigin() throws Exception {
        mockMvc.perform(
                        options("/api/v1/books")
                                .header("Origin", "http://172.20.10.2:5174")
                                .header("Access-Control-Request-Method", "GET"))
                .andExpect(status().isOk())
                .andExpect(
                        header().string("Access-Control-Allow-Origin", "http://172.20.10.2:5174"));
    }
}
