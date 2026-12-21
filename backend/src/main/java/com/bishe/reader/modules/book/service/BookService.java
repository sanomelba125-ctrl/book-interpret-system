package com.bishe.reader.modules.book.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bishe.reader.common.cache.BookCacheEvictor;
import com.bishe.reader.common.config.AppProperties;
import com.bishe.reader.common.config.CacheConfig;
import com.bishe.reader.common.exception.BizException;
import com.bishe.reader.common.exception.ErrorCode;
import com.bishe.reader.common.policy.CopyrightPolicy;
import com.bishe.reader.common.util.Ids;
import com.bishe.reader.common.util.JsonColumns;
import com.bishe.reader.common.util.TaskStatuses;
import com.bishe.reader.modules.book.dto.BookConceptsDto;
import com.bishe.reader.modules.book.dto.BookDetailDto;
import com.bishe.reader.modules.book.dto.BookSummaryDto;
import com.bishe.reader.modules.book.dto.ChapterItemDto;
import com.bishe.reader.modules.book.dto.UpdateBookRequest;
import com.bishe.reader.modules.book.entity.BookChapterEntity;
import com.bishe.reader.modules.book.entity.BookConceptEntity;
import com.bishe.reader.modules.book.entity.BookEntity;
import com.bishe.reader.modules.book.entity.BookParagraphEntity;
import com.bishe.reader.modules.book.mapper.BookChapterMapper;
import com.bishe.reader.modules.book.mapper.BookConceptMapper;
import com.bishe.reader.modules.book.mapper.BookMapper;
import com.bishe.reader.modules.book.mapper.BookParagraphMapper;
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
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.CharBuffer;
import java.nio.charset.Charset;
import java.nio.charset.CharsetDecoder;
import java.nio.charset.CoderResult;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.stream.Stream;
import java.util.zip.ZipEntry;
import java.util.zip.ZipException;
import java.util.zip.ZipInputStream;
import lombok.extern.slf4j.Slf4j;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import org.springframework.web.multipart.MultipartFile;

/** 图书上传、元数据管理、版权策略变更、级联删除与章节目录读取。 */
@Slf4j
@Service
public class BookService {

    private static final Set<String> ALLOWED_EXTENSIONS = Set.of("epub", "txt");
    private static final int SNIFF_CHUNK_BYTES = 8192;
    private static final int TXT_SAMPLE_BYTES = 65536;
    private static final int MAX_EPUB_ENTRIES = 5000;
    private static final long MAX_EPUB_INSPECT_BYTES = 64L * 1024 * 1024;
    private static final long MAX_EPUB_COMPRESSION_RATIO = 100L;
    private static final long COMPRESSION_RATIO_FLOOR_BYTES = 2L * 1024 * 1024;
    private static final int MAX_MIMETYPE_BYTES = 128;
    private static final Charset GB18030 = Charset.forName("GB18030");

    private final BookMapper bookMapper;
    private final BookChapterMapper bookChapterMapper;
    private final BookParagraphMapper bookParagraphMapper;
    private final CompileJobMapper compileJobMapper;
    private final ChapterCompileTaskMapper chapterCompileTaskMapper;
    private final InterpretationBlockMapper interpretationBlockMapper;
    private final CritiqueCardMapper critiqueCardMapper;
    private final BlockRewriteDiffMapper blockRewriteDiffMapper;
    private final BookConceptMapper bookConceptMapper;
    private final BookCacheEvictor cacheEvictor;
    private final AppProperties appProperties;

    public BookService(
            BookMapper bookMapper,
            BookChapterMapper bookChapterMapper,
            BookParagraphMapper bookParagraphMapper,
            CompileJobMapper compileJobMapper,
            ChapterCompileTaskMapper chapterCompileTaskMapper,
            InterpretationBlockMapper interpretationBlockMapper,
            CritiqueCardMapper critiqueCardMapper,
            BlockRewriteDiffMapper blockRewriteDiffMapper,
            BookConceptMapper bookConceptMapper,
            BookCacheEvictor cacheEvictor,
            AppProperties appProperties) {
        this.bookMapper = bookMapper;
        this.bookChapterMapper = bookChapterMapper;
        this.bookParagraphMapper = bookParagraphMapper;
        this.compileJobMapper = compileJobMapper;
        this.chapterCompileTaskMapper = chapterCompileTaskMapper;
        this.interpretationBlockMapper = interpretationBlockMapper;
        this.critiqueCardMapper = critiqueCardMapper;
        this.blockRewriteDiffMapper = blockRewriteDiffMapper;
        this.bookConceptMapper = bookConceptMapper;
        this.cacheEvictor = cacheEvictor;
        this.appProperties = appProperties;
    }

    @Transactional
    public BookSummaryDto uploadBook(
            MultipartFile file,
            String rawBookId,
            String rawTitle,
            String rawAuthor,
            String rawPolicy,
            boolean overwrite) {
        if (file == null || file.isEmpty()) {
            throw new BizException(ErrorCode.EMPTY_FILE);
        }

        String originalName = safeFileName(file.getOriginalFilename());
        String ext = extractExtension(originalName);
        if (!ALLOWED_EXTENSIONS.contains(ext)) {
            throw new BizException(ErrorCode.UNSUPPORTED_FILE_TYPE);
        }
        verifyFileContent(file, ext);

        String bookId = resolveBookId(rawBookId, originalName);
        CopyrightPolicy policy = CopyrightPolicy.parseOrNull(rawPolicy);
        if (policy == null) {
            policy = CopyrightPolicy.RESTRICTED_SANDBOX;
        }
        String baseTitle = stripExtension(originalName);
        String title =
                (rawTitle == null || rawTitle.isBlank())
                        ? (baseTitle.isBlank() ? bookId : truncate(baseTitle, 255))
                        : truncate(rawTitle.trim(), 255);
        String author = rawAuthor == null ? "" : truncate(rawAuthor.trim(), 128);

        BookEntity existing = findBookEntityForUpdate(bookId);
        if (existing != null && !overwrite) {
            throw new BizException(ErrorCode.BOOK_ALREADY_EXISTS);
        }
        if (existing != null && hasActiveCompileJob(existing.getBookId())) {
            throw new BizException(ErrorCode.BOOK_COMPILE_IN_PROGRESS);
        }

        String relativeSourcePath = bookId + "/source." + ext;
        Path root = uploadRoot();
        Path bookDir = root.resolve(bookId).normalize();
        Path target = bookDir.resolve("source." + ext).normalize();
        if (!bookDir.startsWith(root) || !target.startsWith(bookDir)) {
            throw new BizException(ErrorCode.INVALID_BOOK_ID);
        }

        Path tmpFile = writeUploadTempFile(file, bookId, bookDir, ext);
        Path targetBackup = null;
        Path superseded = null;
        Path supersededBackup = null;
        boolean movedToTarget = false;
        boolean createdNewBook = existing == null;
        boolean syncRegistered = false;
        try {
            BookEntity entity;
            if (existing == null) {
                entity = new BookEntity();
                entity.setBookId(bookId);
                entity.setTitle(title);
                entity.setAuthor(author);
                entity.setCopyrightPolicy(policy.name());
                entity.setSourcePath(relativeSourcePath);
                entity.setTotalChapters(0);
                entity.setCreatedAt(LocalDateTime.now(ZoneOffset.UTC));
                try {
                    bookMapper.insert(entity);
                } catch (DuplicateKeyException ex) {
                    throw new BizException(ErrorCode.BOOK_ALREADY_EXISTS);
                }
            } else {
                entity = existing;
                entity.setTitle(title);
                if (rawAuthor != null) {
                    entity.setAuthor(author);
                }
                entity.setCopyrightPolicy(policy.name());
                entity.setSourcePath(relativeSourcePath);
                entity.setTotalChapters(0);
                bookMapper.updateById(entity);
                // 覆盖重传必须级联清理全部 8 张子表，避免旧任务/旧解读/旧段落与新源文件错位
                deleteAllBookChildren(entity.getBookId());
            }

            if (Files.exists(target)) {
                targetBackup =
                        bookDir.resolve(
                                        ".source-"
                                                + ext
                                                + "-"
                                                + UUID.randomUUID().toString().replace("-", "")
                                                + ".bak")
                                .normalize();
                atomicMoveFile(target, targetBackup);
            }

            atomicMoveFile(tmpFile, target);
            movedToTarget = true;

            String otherExt = "epub".equals(ext) ? "txt" : "epub";
            Path candidateSuperseded = bookDir.resolve("source." + otherExt).normalize();
            if (candidateSuperseded.startsWith(bookDir) && Files.exists(candidateSuperseded)) {
                superseded = candidateSuperseded;
                supersededBackup =
                        bookDir.resolve(
                                        ".source-"
                                                + otherExt
                                                + "-"
                                                + UUID.randomUUID().toString().replace("-", "")
                                                + ".bak")
                                .normalize();
                atomicMoveFile(superseded, supersededBackup);
            }

            final Path finalTargetBackup = targetBackup;
            final Path finalSuperseded = superseded;
            final Path finalSupersededBackup = supersededBackup;
            if (TransactionSynchronizationManager.isSynchronizationActive()) {
                TransactionSynchronizationManager.registerSynchronization(
                        new TransactionSynchronization() {
                            @Override
                            public void afterCompletion(int status) {
                                if (status == STATUS_COMMITTED) {
                                    deleteFileQuietly(finalTargetBackup);
                                    deleteFileQuietly(finalSupersededBackup);
                                } else {
                                    rollbackUploadedFiles(
                                            target,
                                            finalTargetBackup,
                                            finalSuperseded,
                                            finalSupersededBackup,
                                            createdNewBook ? bookDir : null);
                                }
                            }
                        });
                syncRegistered = true;
            } else {
                deleteFileQuietly(finalTargetBackup);
                deleteFileQuietly(finalSupersededBackup);
            }

            cacheEvictor.evictBookAfterCommit(entity.getBookId());
            log.info(
                    "uploaded book={} ext={} policy={} overwrite={} bytes={}",
                    entity.getBookId(),
                    ext,
                    policy,
                    overwrite,
                    file.getSize());
            return toSummary(
                    entity,
                    findLatestJob(entity.getBookId()),
                    countCompletedChapters(entity.getBookId()));
        } catch (BizException ex) {
            if (!syncRegistered) {
                cleanupFailedUpload(
                        tmpFile,
                        movedToTarget,
                        target,
                        targetBackup,
                        superseded,
                        supersededBackup,
                        createdNewBook ? bookDir : null);
            }
            throw ex;
        } catch (Exception ex) {
            if (!syncRegistered) {
                cleanupFailedUpload(
                        tmpFile,
                        movedToTarget,
                        target,
                        targetBackup,
                        superseded,
                        supersededBackup,
                        createdNewBook ? bookDir : null);
            }
            if (ex instanceof IOException) {
                log.error("failed to store uploaded file for book={}", bookId, ex);
                throw new BizException(ErrorCode.STORAGE_ERROR);
            }
            if (ex instanceof RuntimeException re) {
                throw re;
            }
            throw new BizException(ErrorCode.STORAGE_ERROR);
        }
    }

    public List<BookSummaryDto> listBooks() {
        List<BookEntity> books =
                bookMapper.selectList(
                        new LambdaQueryWrapper<BookEntity>()
                                .orderByDesc(BookEntity::getCreatedAt)
                                .orderByAsc(BookEntity::getBookId));
        if (books.isEmpty()) {
            return List.of();
        }
        List<CompileJobEntity> allJobs =
                compileJobMapper.selectList(
                        new LambdaQueryWrapper<CompileJobEntity>()
                                .select(
                                        CompileJobEntity::getId,
                                        CompileJobEntity::getTaskId,
                                        CompileJobEntity::getBookId,
                                        CompileJobEntity::getStatus,
                                        CompileJobEntity::getUpdatedAt,
                                        CompileJobEntity::getCreatedAt)
                                .orderByDesc(CompileJobEntity::getCreatedAt)
                                .orderByDesc(CompileJobEntity::getId));
        Map<String, CompileJobEntity> latestJobByBook = new HashMap<>();
        for (CompileJobEntity job : allJobs) {
            if (job.getBookId() != null) {
                latestJobByBook.putIfAbsent(normalizeBookKey(job.getBookId()), job);
            }
        }

        List<ChapterCompileTaskEntity> completedTasks =
                chapterCompileTaskMapper.selectList(
                        new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                                .select(
                                        ChapterCompileTaskEntity::getBookId,
                                        ChapterCompileTaskEntity::getChapterNo)
                                .in(
                                        ChapterCompileTaskEntity::getStatus,
                                        TaskStatuses.READABLE_CHAPTER_STATUSES));
        Map<String, Set<Integer>> completedChaptersByBook = new HashMap<>();
        for (ChapterCompileTaskEntity ct : completedTasks) {
            if (ct.getBookId() != null && ct.getChapterNo() != null) {
                completedChaptersByBook
                        .computeIfAbsent(normalizeBookKey(ct.getBookId()), k -> new HashSet<>())
                        .add(ct.getChapterNo());
            }
        }

        List<BookSummaryDto> out = new ArrayList<>(books.size());
        for (BookEntity book : books) {
            String key = normalizeBookKey(book.getBookId());
            int completedCount = completedChaptersByBook.getOrDefault(key, Set.of()).size();
            out.add(toSummary(book, latestJobByBook.get(key), completedCount));
        }
        return out;
    }

    public BookDetailDto getBookDetail(String rawBookId) {
        String bookId = Ids.requireBookId(rawBookId);
        BookEntity book = requireBook(bookId);
        String canonicalBookId = book.getBookId();
        Long parsedCount =
                bookChapterMapper.selectCount(
                        new LambdaQueryWrapper<BookChapterEntity>()
                                .eq(BookChapterEntity::getBookId, canonicalBookId));
        CompileJobEntity latest = findLatestJob(canonicalBookId);
        BookDetailDto.LatestTaskDto latestDto =
                latest == null
                        ? null
                        : BookDetailDto.LatestTaskDto.builder()
                                .taskId(latest.getTaskId())
                                .jobType(latest.getJobType())
                                .status(latest.getStatus())
                                .mode(latest.getMode())
                                .totalChapters(safeInt(latest.getTotalChapters()))
                                .completedChapters(safeInt(latest.getCompletedChapters()))
                                .errorMessage(latest.getErrorMessage())
                                .updatedAt(latest.getUpdatedAt())
                                .finishedAt(latest.getFinishedAt())
                                .build();
        return BookDetailDto.builder()
                .bookId(canonicalBookId)
                .title(book.getTitle())
                .author(book.getAuthor())
                .copyrightPolicy(CopyrightPolicy.fromDbValue(book.getCopyrightPolicy()).name())
                .hasSourceFile(hasReadableSource(book.getSourcePath()))
                .totalChapters(safeInt(book.getTotalChapters()))
                .parsedChapterCount(parsedCount == null ? 0 : parsedCount.intValue())
                .latestTask(latestDto)
                .createdAt(book.getCreatedAt())
                .build();
    }

    @Transactional
    public BookSummaryDto updateBook(String rawBookId, UpdateBookRequest request) {
        String bookId = Ids.requireBookId(rawBookId);
        if (request == null || (request.getTitle() == null && request.getAuthor() == null)) {
            throw new BizException(ErrorCode.BAD_REQUEST, "至少需要提供 title 或 author 之一");
        }
        BookEntity book = requireBookForUpdate(bookId);
        if (request.getTitle() != null) {
            if (request.getTitle().isBlank()) {
                throw new BizException(ErrorCode.BAD_REQUEST, "title 不能为空白");
            }
            book.setTitle(truncate(request.getTitle().trim(), 255));
        }
        if (request.getAuthor() != null) {
            book.setAuthor(truncate(request.getAuthor().trim(), 128));
        }
        bookMapper.updateById(book);
        cacheEvictor.evictBookAfterCommit(book.getBookId());
        log.info("updated book metadata book={}", book.getBookId());
        return toSummary(
                book, findLatestJob(book.getBookId()), countCompletedChapters(book.getBookId()));
    }

    @Transactional
    public String deleteBook(String rawBookId) {
        String bookId = Ids.requireBookId(rawBookId);
        BookEntity book = requireBookForUpdate(bookId);
        String canonicalBookId = book.getBookId();
        if (hasActiveCompileJob(canonicalBookId)) {
            throw new BizException(ErrorCode.BOOK_COMPILE_IN_PROGRESS);
        }

        deleteAllBookChildren(canonicalBookId);
        bookMapper.deleteById(book.getId());

        cacheEvictor.evictBookAfterCommit(canonicalBookId);
        Runnable removeUploadDir = () -> deleteBookUploadDirQuietly(canonicalBookId);
        if (TransactionSynchronizationManager.isSynchronizationActive()) {
            TransactionSynchronizationManager.registerSynchronization(
                    new TransactionSynchronization() {
                        @Override
                        public void afterCommit() {
                            removeUploadDir.run();
                        }
                    });
        } else {
            removeUploadDir.run();
        }
        log.info("deleted book and all associated artifacts book={}", canonicalBookId);
        return canonicalBookId;
    }

    @Transactional
    public BookSummaryDto updatePolicy(String rawBookId, String rawPolicy) {
        String bookId = Ids.requireBookId(rawBookId);
        CopyrightPolicy policy = CopyrightPolicy.parseOrNull(rawPolicy);
        if (policy == null) {
            throw new BizException(ErrorCode.INVALID_COPYRIGHT_POLICY);
        }
        BookEntity book = requireBookForUpdate(bookId);
        if (hasActiveCompileJob(book.getBookId())) {
            throw new BizException(ErrorCode.BOOK_COMPILE_IN_PROGRESS);
        }
        book.setCopyrightPolicy(policy.name());
        bookMapper.updateById(book);
        cacheEvictor.evictBookAfterCommit(book.getBookId());
        log.info("updated copyright policy book={} policy={}", book.getBookId(), policy);
        return toSummary(
                book, findLatestJob(book.getBookId()), countCompletedChapters(book.getBookId()));
    }

    public List<ChapterItemDto> listChapters(String bookId) {
        String validated = Ids.requireBookId(bookId);
        String cacheKey = validated + ":all";
        return cacheEvictor.getOrCompute(
                CacheConfig.BOOK_CHAPTERS, cacheKey, validated, () -> loadChapters(validated));
    }

    private List<ChapterItemDto> loadChapters(String validated) {
        BookEntity book = requireBook(validated);
        String canonicalBookId = book.getBookId();

        List<BookChapterEntity> chapters =
                bookChapterMapper.selectList(
                        new LambdaQueryWrapper<BookChapterEntity>()
                                .eq(BookChapterEntity::getBookId, canonicalBookId)
                                .orderByAsc(BookChapterEntity::getChapterNo));
        List<ChapterCompileTaskEntity> tasks =
                chapterCompileTaskMapper.selectList(
                        new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                                .select(
                                        ChapterCompileTaskEntity::getId,
                                        ChapterCompileTaskEntity::getTaskId,
                                        ChapterCompileTaskEntity::getBookId,
                                        ChapterCompileTaskEntity::getChapterNo,
                                        ChapterCompileTaskEntity::getStatus,
                                        ChapterCompileTaskEntity::getFaithfulnessScore,
                                        ChapterCompileTaskEntity::getCompletenessScore,
                                        ChapterCompileTaskEntity::getConcisenessRatio,
                                        ChapterCompileTaskEntity::getRewriteRounds,
                                        ChapterCompileTaskEntity::getElapsedMs,
                                        ChapterCompileTaskEntity::getUpdatedAt)
                                .eq(ChapterCompileTaskEntity::getBookId, canonicalBookId)
                                .orderByDesc(ChapterCompileTaskEntity::getUpdatedAt)
                                .orderByDesc(ChapterCompileTaskEntity::getId));

        // 与 ReadingService 对齐：每章优先取最新可读 COMPLETED*/EVALUATED_* 任务，无可读任务时回退最新任务
        Map<Integer, ChapterCompileTaskEntity> latestReadableByChapter = new HashMap<>();
        Map<Integer, ChapterCompileTaskEntity> latestAnyByChapter = new HashMap<>();
        for (ChapterCompileTaskEntity task : tasks) {
            latestAnyByChapter.putIfAbsent(task.getChapterNo(), task);
            if (TaskStatuses.isReadable(task.getStatus())) {
                latestReadableByChapter.putIfAbsent(task.getChapterNo(), task);
            }
        }
        Map<Integer, ChapterCompileTaskEntity> chosenByChapter = new HashMap<>(latestAnyByChapter);
        chosenByChapter.putAll(latestReadableByChapter);

        Set<String> selectedTaskIds = new HashSet<>();
        for (ChapterCompileTaskEntity t : chosenByChapter.values()) {
            if (t.getTaskId() != null) {
                selectedTaskIds.add(t.getTaskId());
            }
        }

        Map<String, Integer> blockCountByKey = new HashMap<>();
        Map<String, Integer> degradedCountByKey = new HashMap<>();
        Map<String, Integer> critiqueCountByKey = new HashMap<>();
        if (!selectedTaskIds.isEmpty()) {
            List<InterpretationBlockEntity> blocks =
                    interpretationBlockMapper.selectList(
                            new LambdaQueryWrapper<InterpretationBlockEntity>()
                                    .select(
                                            InterpretationBlockEntity::getTaskId,
                                            InterpretationBlockEntity::getChapterNo,
                                            InterpretationBlockEntity::getDegradedToQuote)
                                    .eq(InterpretationBlockEntity::getBookId, canonicalBookId)
                                    .in(InterpretationBlockEntity::getTaskId, selectedTaskIds));
            for (InterpretationBlockEntity b : blocks) {
                String key = b.getTaskId() + ":" + b.getChapterNo();
                blockCountByKey.merge(key, 1, Integer::sum);
                if (Boolean.TRUE.equals(b.getDegradedToQuote())) {
                    degradedCountByKey.merge(key, 1, Integer::sum);
                }
            }

            List<CritiqueCardEntity> cards =
                    critiqueCardMapper.selectList(
                            new LambdaQueryWrapper<CritiqueCardEntity>()
                                    .select(
                                            CritiqueCardEntity::getTaskId,
                                            CritiqueCardEntity::getChapterNo)
                                    .eq(CritiqueCardEntity::getBookId, canonicalBookId)
                                    .in(CritiqueCardEntity::getTaskId, selectedTaskIds));
            for (CritiqueCardEntity c : cards) {
                String key = c.getTaskId() + ":" + c.getChapterNo();
                critiqueCountByKey.merge(key, 1, Integer::sum);
            }
        }

        if (!chapters.isEmpty()) {
            List<ChapterItemDto> result = new ArrayList<>(chapters.size());
            for (BookChapterEntity ch : chapters) {
                result.add(
                        toChapterItem(
                                ch,
                                chosenByChapter.get(ch.getChapterNo()),
                                blockCountByKey,
                                degradedCountByKey,
                                critiqueCountByKey));
            }
            return result;
        }
        // 兼容仅有 Phase-1 章节任务记录、尚无 book_chapters 元数据的存量书
        return chosenByChapter.values().stream()
                .sorted(Comparator.comparingInt(ChapterCompileTaskEntity::getChapterNo))
                .map(
                        t ->
                                toChapterItem(
                                        null,
                                        t,
                                        blockCountByKey,
                                        degradedCountByKey,
                                        critiqueCountByKey))
                .toList();
    }

    public BookConceptsDto listConcepts(String bookId, String taskId) {
        String validatedBookId = Ids.requireBookId(bookId);
        String validatedTaskId = Ids.optionalTaskId(taskId);
        String cacheKey =
                validatedBookId + ":" + (validatedTaskId == null ? "latest" : validatedTaskId);
        return cacheEvictor.getOrCompute(
                CacheConfig.BOOK_CONCEPTS,
                cacheKey,
                validatedBookId,
                () -> loadConcepts(validatedBookId, validatedTaskId));
    }

    private BookConceptsDto loadConcepts(String validatedBookId, String validatedTaskId) {
        BookEntity book = requireBook(validatedBookId);
        String canonicalBookId = book.getBookId();
        String policy = CopyrightPolicy.fromDbValue(book.getCopyrightPolicy()).name();

        String resolvedTaskId = validatedTaskId;
        if (resolvedTaskId != null) {
            ensureTaskOwnedByBook(resolvedTaskId, canonicalBookId);
        } else {
            BookConceptEntity latestRow =
                    bookConceptMapper.selectOne(
                            new LambdaQueryWrapper<BookConceptEntity>()
                                    .select(BookConceptEntity::getTaskId)
                                    .eq(BookConceptEntity::getBookId, canonicalBookId)
                                    .orderByDesc(BookConceptEntity::getCreatedAt)
                                    .orderByDesc(BookConceptEntity::getId)
                                    .last("LIMIT 1"));
            if (latestRow != null && latestRow.getTaskId() != null) {
                resolvedTaskId = latestRow.getTaskId();
            } else {
                CompileJobEntity latestJob = findLatestJob(canonicalBookId);
                resolvedTaskId = latestJob != null ? latestJob.getTaskId() : null;
            }
        }

        List<BookConceptEntity> rows =
                resolvedTaskId == null
                        ? List.of()
                        : bookConceptMapper.selectList(
                                new LambdaQueryWrapper<BookConceptEntity>()
                                        .eq(BookConceptEntity::getBookId, canonicalBookId)
                                        .eq(BookConceptEntity::getTaskId, resolvedTaskId)
                                        .orderByAsc(BookConceptEntity::getFirstChapterNo)
                                        .orderByAsc(BookConceptEntity::getSeqNo)
                                        .orderByAsc(BookConceptEntity::getId));

        List<BookConceptsDto.ConceptItemDto> items =
                rows.stream()
                        .map(
                                r ->
                                        BookConceptsDto.ConceptItemDto.builder()
                                                .seqNo(safeInt(r.getSeqNo()))
                                                .concept(r.getConcept())
                                                .aliases(
                                                        JsonColumns.readStringList(
                                                                r.getAliasesJson()))
                                                .firstChapterNo(safeInt(r.getFirstChapterNo()))
                                                .firstParaId(r.getFirstParaId())
                                                .briefDef(r.getBriefDef())
                                                .build())
                        .toList();

        return BookConceptsDto.builder()
                .bookId(canonicalBookId)
                .bookTitle(book.getTitle())
                .copyrightPolicy(policy)
                .taskId(resolvedTaskId)
                .totalCount(items.size())
                .concepts(items)
                .build();
    }

    public void ensureTaskOwnedByBook(String taskId, String canonicalBookId) {
        CompileJobEntity job =
                compileJobMapper.selectOne(
                        new LambdaQueryWrapper<CompileJobEntity>()
                                .select(CompileJobEntity::getBookId)
                                .eq(CompileJobEntity::getTaskId, taskId)
                                .last("LIMIT 1"));
        if (job != null
                && job.getBookId() != null
                && !job.getBookId().equalsIgnoreCase(canonicalBookId)) {
            throw new BizException(ErrorCode.TASK_OWNERSHIP_CONFLICT);
        }
        ChapterCompileTaskEntity chTask =
                chapterCompileTaskMapper.selectOne(
                        new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                                .select(ChapterCompileTaskEntity::getBookId)
                                .eq(ChapterCompileTaskEntity::getTaskId, taskId)
                                .last("LIMIT 1"));
        if (chTask != null
                && chTask.getBookId() != null
                && !chTask.getBookId().equalsIgnoreCase(canonicalBookId)) {
            throw new BizException(ErrorCode.TASK_OWNERSHIP_CONFLICT);
        }
        BookConceptEntity conceptOwner =
                bookConceptMapper.selectOne(
                        new LambdaQueryWrapper<BookConceptEntity>()
                                .select(BookConceptEntity::getBookId)
                                .eq(BookConceptEntity::getTaskId, taskId)
                                .last("LIMIT 1"));
        if (conceptOwner != null
                && conceptOwner.getBookId() != null
                && !conceptOwner.getBookId().equalsIgnoreCase(canonicalBookId)) {
            throw new BizException(ErrorCode.TASK_OWNERSHIP_CONFLICT);
        }
    }

    public BookEntity requireBook(String bookId) {
        BookEntity entity = findBookEntity(bookId);
        if (entity == null) {
            throw new BizException(ErrorCode.BOOK_NOT_FOUND);
        }
        return entity;
    }

    public BookEntity requireBookForUpdate(String bookId) {
        BookEntity entity = findBookEntityForUpdate(bookId);
        if (entity == null) {
            throw new BizException(ErrorCode.BOOK_NOT_FOUND);
        }
        return entity;
    }

    public BookEntity findBookEntity(String rawBookId) {
        String canonical = Ids.requireBookId(rawBookId);
        return bookMapper.selectOne(
                new LambdaQueryWrapper<BookEntity>().eq(BookEntity::getBookId, canonical));
    }

    public BookEntity findBookEntityForUpdate(String rawBookId) {
        String canonical = Ids.requireBookId(rawBookId);
        return bookMapper.selectByBookIdForUpdate(canonical);
    }

    private void deleteAllBookChildren(String canonicalBookId) {
        bookConceptMapper.delete(
                new LambdaQueryWrapper<BookConceptEntity>()
                        .eq(BookConceptEntity::getBookId, canonicalBookId));
        blockRewriteDiffMapper.delete(
                new LambdaQueryWrapper<BlockRewriteDiffEntity>()
                        .eq(BlockRewriteDiffEntity::getBookId, canonicalBookId));
        critiqueCardMapper.delete(
                new LambdaQueryWrapper<CritiqueCardEntity>()
                        .eq(CritiqueCardEntity::getBookId, canonicalBookId));
        interpretationBlockMapper.delete(
                new LambdaQueryWrapper<InterpretationBlockEntity>()
                        .eq(InterpretationBlockEntity::getBookId, canonicalBookId));
        chapterCompileTaskMapper.delete(
                new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                        .eq(ChapterCompileTaskEntity::getBookId, canonicalBookId));
        compileJobMapper.delete(
                new LambdaQueryWrapper<CompileJobEntity>()
                        .eq(CompileJobEntity::getBookId, canonicalBookId));
        bookParagraphMapper.delete(
                new LambdaQueryWrapper<BookParagraphEntity>()
                        .eq(BookParagraphEntity::getBookId, canonicalBookId));
        bookChapterMapper.delete(
                new LambdaQueryWrapper<BookChapterEntity>()
                        .eq(BookChapterEntity::getBookId, canonicalBookId));
    }

    public boolean hasActiveCompileJob(String bookId) {
        Long active =
                compileJobMapper.selectCount(
                        new LambdaQueryWrapper<CompileJobEntity>()
                                .eq(CompileJobEntity::getBookId, bookId)
                                .in(CompileJobEntity::getStatus, TaskStatuses.ACTIVE_JOB_STATUSES));
        return active != null && active > 0;
    }

    public CompileJobEntity findLatestJob(String bookId) {
        return compileJobMapper.selectOne(
                new LambdaQueryWrapper<CompileJobEntity>()
                        .eq(CompileJobEntity::getBookId, bookId)
                        .orderByDesc(CompileJobEntity::getCreatedAt)
                        .orderByDesc(CompileJobEntity::getId)
                        .last("LIMIT 1"));
    }

    public CompileJobEntity findLatestCompletedBookJob(String bookId) {
        return compileJobMapper.selectOne(
                new LambdaQueryWrapper<CompileJobEntity>()
                        .eq(CompileJobEntity::getBookId, bookId)
                        .eq(CompileJobEntity::getJobType, "BOOK_COMPILE")
                        .in(CompileJobEntity::getStatus, TaskStatuses.READABLE_CHAPTER_STATUSES)
                        .orderByDesc(CompileJobEntity::getUpdatedAt)
                        .orderByDesc(CompileJobEntity::getId)
                        .last("LIMIT 1"));
    }

    public Path resolveSourcePath(String storedSourcePath) {
        if (storedSourcePath == null || storedSourcePath.isBlank()) {
            return null;
        }
        try {
            Path candidate = Path.of(storedSourcePath.trim());
            if (candidate.isAbsolute()) {
                return candidate.normalize();
            }
            Path root = uploadRoot();
            Path resolved = root.resolve(candidate).normalize();
            if (!resolved.startsWith(root)) {
                return null;
            }
            return resolved;
        } catch (Exception ex) {
            return null;
        }
    }

    public boolean hasReadableSource(String sourcePath) {
        Path resolved = resolveSourcePath(sourcePath);
        if (resolved == null) {
            return false;
        }
        try {
            return Files.isRegularFile(resolved);
        } catch (Exception ex) {
            return false;
        }
    }

    private int countCompletedChapters(String bookId) {
        List<ChapterCompileTaskEntity> rows =
                chapterCompileTaskMapper.selectList(
                        new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                                .select(ChapterCompileTaskEntity::getChapterNo)
                                .eq(ChapterCompileTaskEntity::getBookId, bookId)
                                .in(
                                        ChapterCompileTaskEntity::getStatus,
                                        TaskStatuses.READABLE_CHAPTER_STATUSES));
        Set<Integer> distinct = new HashSet<>();
        for (ChapterCompileTaskEntity r : rows) {
            if (r.getChapterNo() != null) {
                distinct.add(r.getChapterNo());
            }
        }
        return distinct.size();
    }

    private ChapterItemDto toChapterItem(
            BookChapterEntity meta,
            ChapterCompileTaskEntity task,
            Map<String, Integer> blockCountByKey,
            Map<String, Integer> degradedCountByKey,
            Map<String, Integer> critiqueCountByKey) {
        int chapterNo = meta != null ? meta.getChapterNo() : task.getChapterNo();
        String taskKey = task != null && task.getTaskId() != null ? task.getTaskId() + ":" + chapterNo : null;
        int blockCount = taskKey == null ? 0 : blockCountByKey.getOrDefault(taskKey, 0);
        boolean hasReading = task != null && TaskStatuses.isReadable(task.getStatus()) && blockCount > 0;
        return ChapterItemDto.builder()
                .chapterNo(chapterNo)
                .chapterTitle(meta != null ? meta.getChapterTitle() : "")
                .sectionCount(meta != null ? safeInt(meta.getSectionCount()) : 0)
                .paraCount(meta != null ? safeInt(meta.getParaCount()) : 0)
                .charCount(meta != null ? safeInt(meta.getCharCount()) : 0)
                .latestTaskId(task != null ? task.getTaskId() : null)
                .status(task != null ? task.getStatus() : "NOT_STARTED")
                .faithfulnessScore(task != null ? task.getFaithfulnessScore() : null)
                .completenessScore(task != null ? task.getCompletenessScore() : null)
                .concisenessRatio(task != null ? task.getConcisenessRatio() : null)
                .rewriteRounds(task != null ? safeInt(task.getRewriteRounds()) : 0)
                .elapsedMs(task != null && task.getElapsedMs() != null ? task.getElapsedMs() : 0L)
                .hasReading(hasReading)
                .degradedBlockCount(taskKey == null ? 0 : degradedCountByKey.getOrDefault(taskKey, 0))
                .critiqueCardCount(taskKey == null ? 0 : critiqueCountByKey.getOrDefault(taskKey, 0))
                .build();
    }

    private BookSummaryDto toSummary(
            BookEntity book, CompileJobEntity latest, int completedChapterCount) {
        return BookSummaryDto.builder()
                .bookId(book.getBookId())
                .title(book.getTitle())
                .author(book.getAuthor())
                .copyrightPolicy(CopyrightPolicy.fromDbValue(book.getCopyrightPolicy()).name())
                .hasSourceFile(hasReadableSource(book.getSourcePath()))
                .totalChapters(safeInt(book.getTotalChapters()))
                .completedChapterCount(completedChapterCount)
                .latestTaskId(latest != null ? latest.getTaskId() : null)
                .latestTaskStatus(latest != null ? latest.getStatus() : null)
                .latestTaskUpdatedAt(latest != null ? latest.getUpdatedAt() : null)
                .createdAt(book.getCreatedAt())
                .build();
    }

    private Path uploadRoot() {
        return Path.of(appProperties.getStorage().getUploadDir()).toAbsolutePath().normalize();
    }

    private Path writeUploadTempFile(MultipartFile file, String bookId, Path bookDir, String ext) {
        Path tmp = null;
        try {
            Files.createDirectories(bookDir);
            tmp =
                    bookDir.resolve(
                                    ".source-"
                                            + ext
                                            + "-"
                                            + UUID.randomUUID().toString().replace("-", "")
                                            + ".tmp")
                            .normalize();
            if (!tmp.startsWith(bookDir)) {
                throw new BizException(ErrorCode.INVALID_BOOK_ID);
            }
            try (InputStream in = file.getInputStream()) {
                Files.copy(in, tmp, StandardCopyOption.REPLACE_EXISTING);
            }
            return tmp;
        } catch (BizException ex) {
            deleteFileQuietly(tmp);
            deleteEmptyDirQuietly(bookDir);
            throw ex;
        } catch (IOException ex) {
            deleteFileQuietly(tmp);
            deleteEmptyDirQuietly(bookDir);
            log.error("failed to stage uploaded file for book={}", bookId, ex);
            throw new BizException(ErrorCode.STORAGE_ERROR);
        } catch (RuntimeException ex) {
            deleteFileQuietly(tmp);
            deleteEmptyDirQuietly(bookDir);
            throw ex;
        }
    }

    private static void atomicMoveFile(Path tmpFile, Path target) throws IOException {
        try {
            Files.move(
                    tmpFile,
                    target,
                    StandardCopyOption.ATOMIC_MOVE,
                    StandardCopyOption.REPLACE_EXISTING);
        } catch (AtomicMoveNotSupportedException ex) {
            Files.move(tmpFile, target, StandardCopyOption.REPLACE_EXISTING);
        }
    }

    private void deleteBookUploadDirQuietly(String canonicalBookId) {
        if (canonicalBookId == null || canonicalBookId.isBlank()) {
            return;
        }
        String normalizedDirName = normalizeBookKey(canonicalBookId);
        deleteUploadSubdirQuietly(normalizedDirName);
        if (!normalizedDirName.equals(canonicalBookId)) {
            deleteUploadSubdirQuietly(canonicalBookId);
        }
    }

    private void deleteUploadSubdirQuietly(String dirName) {
        Path root = uploadRoot();
        Path bookDir = root.resolve(dirName).normalize();
        if (!bookDir.startsWith(root) || bookDir.equals(root) || !Files.exists(bookDir)) {
            return;
        }
        try (Stream<Path> walk = Files.walk(bookDir)) {
            walk.sorted(Comparator.reverseOrder()).forEach(BookService::deleteFileQuietly);
        } catch (IOException ex) {
            log.warn("failed to clean upload directory for deleted book={}", dirName, ex);
        }
    }

    private static void cleanupFailedUpload(
            Path tmpFile,
            boolean movedToTarget,
            Path target,
            Path targetBackup,
            Path superseded,
            Path supersededBackup,
            Path newBookDir) {
        deleteFileQuietly(tmpFile);
        if (movedToTarget) {
            rollbackUploadedFiles(target, targetBackup, superseded, supersededBackup, newBookDir);
        } else {
            restoreFileQuietly(targetBackup, target);
            restoreFileQuietly(supersededBackup, superseded);
            deleteEmptyDirQuietly(newBookDir);
        }
    }

    private static void rollbackUploadedFiles(
            Path target,
            Path targetBackup,
            Path superseded,
            Path supersededBackup,
            Path newBookDir) {
        if (targetBackup != null && Files.exists(targetBackup)) {
            restoreFileQuietly(targetBackup, target);
        } else {
            deleteFileQuietly(target);
        }
        if (supersededBackup != null && superseded != null && Files.exists(supersededBackup)) {
            restoreFileQuietly(supersededBackup, superseded);
        }
        deleteEmptyDirQuietly(newBookDir);
    }

    private static void restoreFileQuietly(Path backup, Path destination) {
        if (backup == null || destination == null || !Files.exists(backup)) {
            return;
        }
        try {
            atomicMoveFile(backup, destination);
        } catch (IOException ignored) {
            // best-effort rollback restore
        }
    }

    private static void deleteFileQuietly(Path path) {
        if (path == null) {
            return;
        }
        try {
            Files.deleteIfExists(path);
        } catch (IOException ignored) {
            // best-effort cleanup
        }
    }

    private static void deleteEmptyDirQuietly(Path dir) {
        if (dir == null || !Files.isDirectory(dir)) {
            return;
        }
        try (Stream<Path> entries = Files.list(dir)) {
            if (entries.findAny().isEmpty()) {
                Files.deleteIfExists(dir);
            }
        } catch (IOException ignored) {
            // best-effort cleanup
        }
    }

    private static void verifyFileContent(MultipartFile file, String ext) {
        if ("epub".equals(ext)) {
            verifyEpubZip(file);
        } else {
            verifyPlainText(file);
        }
    }

    private static void verifyEpubZip(MultipartFile file) {
        byte[] magic = new byte[4];
        int magicRead;
        try (InputStream in = file.getInputStream()) {
            magicRead = in.readNBytes(magic, 0, 4);
        } catch (IOException ex) {
            throw new BizException(ErrorCode.INVALID_FILE_CONTENT, "EPUB 文件读取失败");
        }
        if (magicRead <= 0) {
            throw new BizException(ErrorCode.EMPTY_FILE);
        }
        // EPUB 必须以 ZIP 本地文件头 PK\x03\x04 起始，拒绝空 ZIP (PK\x05\x06) 或非 ZIP 容器
        if (magicRead < 4
                || magic[0] != 0x50
                || magic[1] != 0x4B
                || magic[2] != 0x03
                || magic[3] != 0x04) {
            throw new BizException(ErrorCode.INVALID_FILE_CONTENT, "EPUB 文件必须是合法 ZIP 容器");
        }

        int entries = 0;
        long totalRead = 0L;
        long archiveSize = file.getSize();
        boolean hasValidMimetype = false;
        boolean hasContainerXml = false;
        byte[] buf = new byte[SNIFF_CHUNK_BYTES];

        try (ZipInputStream zis = new ZipInputStream(file.getInputStream())) {
            ZipEntry entry;
            while ((entry = zis.getNextEntry()) != null) {
                entries++;
                if (entries > MAX_EPUB_ENTRIES) {
                    throw new BizException(ErrorCode.INVALID_FILE_CONTENT, "EPUB 归档条目数量超限");
                }
                String name = entry.getName();
                if (!isSafeZipEntryName(name)) {
                    throw new BizException(ErrorCode.INVALID_FILE_CONTENT, "EPUB 归档包含非法路径条目");
                }
                if ("mimetype".equals(name)) {
                    byte[] mtBuf = zis.readNBytes(MAX_MIMETYPE_BYTES + 1);
                    if (mtBuf.length > MAX_MIMETYPE_BYTES) {
                        throw new BizException(
                                ErrorCode.INVALID_FILE_CONTENT, "EPUB mimetype 条目体积超出限制");
                    }
                    totalRead += mtBuf.length;
                    if (totalRead > MAX_EPUB_INSPECT_BYTES) {
                        throw new BizException(
                                ErrorCode.INVALID_FILE_CONTENT, "EPUB 归档体积超出安全检查阈值");
                    }
                    String mt = new String(mtBuf, StandardCharsets.US_ASCII).trim();
                    if ("application/epub+zip".equals(mt)) {
                        hasValidMimetype = true;
                    }
                } else {
                    boolean isContainer = "META-INF/container.xml".equals(name);
                    long entryBytes = 0L;
                    long compressedSize = entry.getCompressedSize();
                    int n;
                    while ((n = zis.read(buf)) > 0) {
                        entryBytes += n;
                        totalRead += n;
                        if (totalRead > MAX_EPUB_INSPECT_BYTES) {
                            throw new BizException(
                                    ErrorCode.INVALID_FILE_CONTENT, "EPUB 归档体积超出安全检查阈值");
                        }
                        if (exceedsCompressionRatio(entryBytes, compressedSize)
                                || exceedsCompressionRatio(totalRead, archiveSize)) {
                            throw new BizException(
                                    ErrorCode.INVALID_FILE_CONTENT, "EPUB 归档压缩比超出安全阈值");
                        }
                    }
                    if (exceedsCompressionRatio(entryBytes, entry.getCompressedSize())) {
                        throw new BizException(
                                ErrorCode.INVALID_FILE_CONTENT, "EPUB 归档压缩比超出安全阈值");
                    }
                    if (isContainer && entryBytes > 0) {
                        hasContainerXml = true;
                    }
                }
                zis.closeEntry();
            }
        } catch (BizException ex) {
            throw ex;
        } catch (ZipException | EOFException | IllegalArgumentException ex) {
            throw new BizException(ErrorCode.INVALID_FILE_CONTENT, "EPUB ZIP 容器损坏或结构非法");
        } catch (IOException ex) {
            throw new BizException(ErrorCode.INVALID_FILE_CONTENT, "EPUB ZIP 容器解析失败");
        }

        if (entries == 0 || !hasValidMimetype || !hasContainerXml) {
            throw new BizException(
                    ErrorCode.INVALID_FILE_CONTENT,
                    "EPUB 文件必须同时包含合法的 application/epub+zip mimetype 与 META-INF/container.xml");
        }
    }

    private static boolean exceedsCompressionRatio(long uncompressedBytes, long compressedBytes) {
        return compressedBytes > 0L
                && uncompressedBytes > COMPRESSION_RATIO_FLOOR_BYTES
                && uncompressedBytes > compressedBytes * MAX_EPUB_COMPRESSION_RATIO;
    }

    private static boolean isSafeZipEntryName(String name) {
        if (name == null || name.isEmpty() || name.indexOf('\0') >= 0) {
            return false;
        }
        if (name.startsWith("/") || name.startsWith("\\")) {
            return false;
        }
        if (name.length() >= 2 && Character.isLetter(name.charAt(0)) && name.charAt(1) == ':') {
            return false;
        }
        String normalized = name.replace('\\', '/');
        for (String segment : normalized.split("/")) {
            if ("..".equals(segment)) {
                return false;
            }
        }
        return true;
    }

    private static void verifyPlainText(MultipartFile file) {
        ByteArrayOutputStream sample = new ByteArrayOutputStream(SNIFF_CHUNK_BYTES);
        long totalBytes = 0L;
        boolean utf16Le = false;
        boolean utf16Be = false;
        byte[] buf = new byte[SNIFF_CHUNK_BYTES];

        try (InputStream in = file.getInputStream()) {
            int read;
            boolean firstChunk = true;
            while ((read = in.read(buf)) > 0) {
                if (firstChunk) {
                    firstChunk = false;
                    if (hasBinaryMagic(buf, read)) {
                        throw new BizException(
                                ErrorCode.INVALID_FILE_CONTENT, "TXT 文件检测到二进制文件头");
                    }
                    utf16Le =
                            read >= 2
                                    && (buf[0] & 0xFF) == 0xFF
                                    && (buf[1] & 0xFF) == 0xFE
                                    && !(read >= 4 && buf[2] == 0 && buf[3] == 0);
                    utf16Be = read >= 2 && (buf[0] & 0xFF) == 0xFE && (buf[1] & 0xFF) == 0xFF;
                }
                if (!utf16Le && !utf16Be) {
                    for (int i = 0; i < read; i++) {
                        if (buf[i] == 0) {
                            throw new BizException(
                                    ErrorCode.INVALID_FILE_CONTENT, "TXT 文件包含非法二进制内容");
                        }
                    }
                }
                if (sample.size() < TXT_SAMPLE_BYTES) {
                    int toCopy = Math.min(read, TXT_SAMPLE_BYTES - sample.size());
                    sample.write(buf, 0, toCopy);
                }
                totalBytes += read;
            }
        } catch (BizException ex) {
            throw ex;
        } catch (IOException ex) {
            throw new BizException(ErrorCode.INVALID_FILE_CONTENT, "TXT 文件读取失败");
        }

        if (totalBytes <= 0) {
            throw new BizException(ErrorCode.EMPTY_FILE);
        }

        byte[] sampleBytes = sample.toByteArray();
        boolean truncated = totalBytes > sampleBytes.length;
        if (utf16Le || utf16Be) {
            if ((totalBytes & 1L) != 0L) {
                throw new BizException(ErrorCode.INVALID_FILE_CONTENT, "UTF-16 TXT 文件字节长度异常");
            }
            int payloadLen = sampleBytes.length - 2;
            if (truncated && (payloadLen & 1) != 0) {
                payloadLen--;
            }
            Charset cs = utf16Le ? StandardCharsets.UTF_16LE : StandardCharsets.UTF_16BE;
            if (!isDecodable(sampleBytes, 2, payloadLen, cs, truncated)) {
                throw new BizException(ErrorCode.INVALID_FILE_CONTENT, "UTF-16 TXT 文件解码失败");
            }
            return;
        }

        if (!isDecodable(sampleBytes, 0, sampleBytes.length, StandardCharsets.UTF_8, truncated)
                && !isDecodable(sampleBytes, 0, sampleBytes.length, GB18030, truncated)) {
            throw new BizException(
                    ErrorCode.INVALID_FILE_CONTENT, "TXT 文件编码不受支持（仅支持 UTF-8 / UTF-16 / GBK）");
        }
    }

    private static boolean hasBinaryMagic(byte[] b, int len) {
        if (len >= 2 && b[0] == 0x4D && b[1] == 0x5A) {
            return true; // MZ (PE/EXE/DLL)
        }
        if (len >= 2 && (b[0] & 0xFF) == 0x1F && (b[1] & 0xFF) == 0x8B) {
            return true; // GZIP
        }
        if (len >= 3 && (b[0] & 0xFF) == 0xFF && (b[1] & 0xFF) == 0xD8 && (b[2] & 0xFF) == 0xFF) {
            return true; // JPEG
        }
        if (len >= 4 && b[0] == 0x7F && b[1] == 0x45 && b[2] == 0x4C && b[3] == 0x46) {
            return true; // ELF
        }
        if (len >= 4
                && b[0] == 0x50
                && b[1] == 0x4B
                && ((b[2] == 0x03 && b[3] == 0x04)
                        || (b[2] == 0x05 && b[3] == 0x06)
                        || (b[2] == 0x07 && b[3] == 0x08))) {
            return true; // ZIP
        }
        if (len >= 5
                && b[0] == 0x25
                && b[1] == 0x50
                && b[2] == 0x44
                && b[3] == 0x46
                && b[4] == 0x2D) {
            return true; // %PDF-
        }
        if (len >= 8
                && (b[0] & 0xFF) == 0x89
                && b[1] == 0x50
                && b[2] == 0x4E
                && b[3] == 0x47
                && b[4] == 0x0D
                && b[5] == 0x0A
                && b[6] == 0x1A
                && b[7] == 0x0A) {
            return true; // PNG
        }
        return false;
    }

    private static boolean isDecodable(
            byte[] bytes, int offset, int length, Charset charset, boolean allowTrailingIncomplete) {
        if (length <= 0) {
            return true;
        }
        CharsetDecoder decoder =
                charset.newDecoder()
                        .onMalformedInput(CodingErrorAction.REPORT)
                        .onUnmappableCharacter(CodingErrorAction.REPORT);
        ByteBuffer in = ByteBuffer.wrap(bytes, offset, length);
        CharBuffer out = CharBuffer.allocate(Math.max(16, length + 4));
        CoderResult cr = decoder.decode(in, out, !allowTrailingIncomplete);
        if (cr.isError()) {
            return false;
        }
        if (!allowTrailingIncomplete) {
            cr = decoder.flush(out);
            return !cr.isError();
        }
        return in.remaining() <= 4;
    }

    private static String resolveBookId(String rawBookId, String originalName) {
        if (rawBookId != null && !rawBookId.isBlank()) {
            return Ids.requireBookId(rawBookId);
        }
        String derived = Ids.deriveBookId(stripExtension(originalName));
        if (derived != null) {
            return derived;
        }
        return "book_" + UUID.randomUUID().toString().replace("-", "").substring(0, 12);
    }

    private static String safeFileName(String raw) {
        if (raw == null || raw.isBlank()) {
            return "";
        }
        int idx = Math.max(raw.lastIndexOf('/'), raw.lastIndexOf('\\'));
        return idx >= 0 ? raw.substring(idx + 1).trim() : raw.trim();
    }

    private static String extractExtension(String name) {
        int dot = name.lastIndexOf('.');
        if (dot < 0 || dot == name.length() - 1) {
            return "";
        }
        return name.substring(dot + 1).toLowerCase(Locale.ROOT);
    }

    private static String stripExtension(String name) {
        int dot = name.lastIndexOf('.');
        return dot > 0 ? name.substring(0, dot) : name;
    }

    private static int safeInt(Integer v) {
        return v == null ? 0 : v;
    }

    private static String normalizeBookKey(String bookId) {
        return bookId == null ? "" : bookId.trim().toLowerCase(Locale.ROOT);
    }

    private static String truncate(String s, int max) {
        if (s == null || max <= 0) {
            return "";
        }
        if (s.length() <= max) {
            return s;
        }
        int end = 0;
        while (end < s.length()) {
            int cp = s.codePointAt(end);
            int units = Character.charCount(cp);
            if (end + units > max) {
                break;
            }
            end += units;
        }
        return s.substring(0, end);
    }
}
