package com.bishe.reader.modules.compile.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bishe.reader.common.cache.BookCacheEvictor;
import com.bishe.reader.common.exception.BizException;
import com.bishe.reader.common.exception.ErrorCode;
import com.bishe.reader.common.policy.CopyrightPolicy;
import com.bishe.reader.common.util.Ids;
import com.bishe.reader.common.util.JsonColumns;
import com.bishe.reader.common.util.TaskStatuses;
import com.bishe.reader.modules.book.entity.BookEntity;
import com.bishe.reader.modules.book.service.BookService;
import com.bishe.reader.modules.compile.client.PythonEngineClient;
import com.bishe.reader.modules.compile.client.PythonEngineClient.PyChapterRefreshPayload;
import com.bishe.reader.modules.compile.client.PythonEngineClient.PyCompileBookPayload;
import com.bishe.reader.modules.compile.dto.AiHealthDto;
import com.bishe.reader.modules.compile.dto.ChapterRefreshRequest;
import com.bishe.reader.modules.compile.dto.CompileAcceptedDto;
import com.bishe.reader.modules.compile.dto.CompileBookRequest;
import com.bishe.reader.modules.compile.dto.TaskStatusDto;
import com.bishe.reader.modules.compile.dto.TaskSummaryItemDto;
import com.bishe.reader.modules.compile.dto.TelemetrySummaryDto;
import com.bishe.reader.modules.compile.entity.ChapterCompileTaskEntity;
import com.bishe.reader.modules.compile.entity.CompileJobEntity;
import com.bishe.reader.modules.compile.mapper.ChapterCompileTaskMapper;
import com.bishe.reader.modules.compile.mapper.CompileJobMapper;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Objects;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/** 编译任务调度代理与 MySQL 任务监控读取（严格零 AI 推理）。 */
@Service
public class CompileService {

    private final BookService bookService;
    private final PythonEngineClient pythonEngineClient;
    private final CompileJobMapper compileJobMapper;
    private final ChapterCompileTaskMapper chapterCompileTaskMapper;
    private final BookCacheEvictor cacheEvictor;

    public CompileService(
            BookService bookService,
            PythonEngineClient pythonEngineClient,
            CompileJobMapper compileJobMapper,
            ChapterCompileTaskMapper chapterCompileTaskMapper,
            BookCacheEvictor cacheEvictor) {
        this.bookService = bookService;
        this.pythonEngineClient = pythonEngineClient;
        this.compileJobMapper = compileJobMapper;
        this.chapterCompileTaskMapper = chapterCompileTaskMapper;
        this.cacheEvictor = cacheEvictor;
    }

    @Transactional
    public CompileAcceptedDto triggerBookCompile(String rawBookId, CompileBookRequest req) {
        String bookId = Ids.requireBookId(rawBookId);
        CompileBookRequest r = req == null ? new CompileBookRequest() : req;
        if (r.getChapters() != null && r.getChapters().isEmpty()) {
            throw new BizException(ErrorCode.BAD_REQUEST, "chapters 不能为空数组；编译全书请省略该字段");
        }
        String taskId = Ids.optionalTaskId(r.getTaskId());
        BookEntity book = bookService.requireBookForUpdate(bookId);
        String canonicalBookId = book.getBookId();
        if (bookService.hasActiveCompileJob(canonicalBookId)) {
            throw new BizException(ErrorCode.AI_ENGINE_BUSY);
        }
        if (taskId != null) {
            assertTaskOwnership(taskId, canonicalBookId);
        }
        String sourcePath = requireReadableSource(book);

        PyCompileBookPayload payload =
                PyCompileBookPayload.builder()
                        .taskId(taskId)
                        .bookId(canonicalBookId)
                        .sourcePath(sourcePath)
                        .title(book.getTitle())
                        .author(book.getAuthor())
                        .copyrightPolicy(
                                CopyrightPolicy.fromDbValue(book.getCopyrightPolicy()).name())
                        .chapters(r.getChapters())
                        .mode(r.getMode() == null ? "offline" : r.getMode())
                        .enableTrack2(r.getEnableTrack2() == null || r.getEnableTrack2())
                        .forceRecompute(Boolean.TRUE.equals(r.getForceRecompute()))
                        .aggPromptVersion(blankToNull(r.getAggPromptVersion()))
                        .maxRewriteRounds(r.getMaxRewriteRounds())
                        .build();

        CompileAcceptedDto accepted = pythonEngineClient.compileBook(payload);
        cacheEvictor.evictBookAfterCommit(canonicalBookId);
        return accepted;
    }

    @Transactional
    public CompileAcceptedDto triggerChapterRefresh(
            String rawBookId, Integer rawChapterNo, ChapterRefreshRequest req) {
        String bookId = Ids.requireBookId(rawBookId);
        int chapterNo = Ids.requireChapterNo(rawChapterNo);
        ChapterRefreshRequest r = req == null ? new ChapterRefreshRequest() : req;
        BookEntity book = bookService.requireBookForUpdate(bookId);
        String canonicalBookId = book.getBookId();
        if (bookService.hasActiveCompileJob(canonicalBookId)) {
            throw new BizException(ErrorCode.AI_ENGINE_BUSY);
        }
        String sourcePath = requireReadableSource(book);

        String taskId = Ids.optionalTaskId(r.getTaskId());
        if (taskId != null) {
            assertTaskOwnership(taskId, canonicalBookId);
        } else {
            CompileJobEntity latestCompletedBook =
                    bookService.findLatestCompletedBookJob(canonicalBookId);
            if (latestCompletedBook != null && latestCompletedBook.getTaskId() != null) {
                taskId = latestCompletedBook.getTaskId();
            } else {
                ChapterCompileTaskEntity latestCompletedCh =
                        chapterCompileTaskMapper.selectOne(
                                new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                                        .select(ChapterCompileTaskEntity::getTaskId)
                                        .eq(ChapterCompileTaskEntity::getBookId, canonicalBookId)
                                        .in(
                                                ChapterCompileTaskEntity::getStatus,
                                                TaskStatuses.READABLE_CHAPTER_STATUSES)
                                        .orderByDesc(ChapterCompileTaskEntity::getUpdatedAt)
                                        .orderByDesc(ChapterCompileTaskEntity::getId)
                                        .last("LIMIT 1"));
                if (latestCompletedCh == null || latestCompletedCh.getTaskId() == null) {
                    throw new BizException(ErrorCode.TASK_NOT_FOUND, "该书尚无已完成的整书编译任务，请先执行整书编译");
                }
                taskId = latestCompletedCh.getTaskId();
            }
        }

        PyChapterRefreshPayload payload =
                PyChapterRefreshPayload.builder()
                        .taskId(taskId)
                        .bookId(canonicalBookId)
                        .sourcePath(sourcePath)
                        .chapterNo(chapterNo)
                        .title(book.getTitle())
                        .author(book.getAuthor())
                        .copyrightPolicy(
                                CopyrightPolicy.fromDbValue(book.getCopyrightPolicy()).name())
                        .mode(r.getMode() == null ? "offline" : r.getMode())
                        .enableTrack2(r.getEnableTrack2() == null || r.getEnableTrack2())
                        .forceRecompute(Boolean.TRUE.equals(r.getForceRecompute()))
                        .aggPromptVersion(blankToNull(r.getAggPromptVersion()))
                        .maxRewriteRounds(r.getMaxRewriteRounds())
                        .build();

        CompileAcceptedDto accepted = pythonEngineClient.refreshChapter(payload);
        cacheEvictor.evictBookAfterCommit(canonicalBookId);
        return accepted;
    }

    public TaskStatusDto getTaskStatus(String rawTaskId) {
        String taskId = Ids.requireTaskId(rawTaskId);
        CompileJobEntity job =
                compileJobMapper.selectOne(
                        new LambdaQueryWrapper<CompileJobEntity>()
                                .eq(CompileJobEntity::getTaskId, taskId));
        List<ChapterCompileTaskEntity> chapters =
                chapterCompileTaskMapper.selectList(
                        new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                                .eq(ChapterCompileTaskEntity::getTaskId, taskId)
                                .orderByAsc(ChapterCompileTaskEntity::getChapterNo));
        if (job == null && chapters.isEmpty()) {
            throw new BizException(ErrorCode.TASK_NOT_FOUND);
        }

        TelemetrySummaryDto metrics = TokenTelemetryAggregator.aggregate(chapters);
        List<TaskStatusDto.ChapterStatusDto> chapterDtos =
                chapters.stream()
                        .map(
                                ch ->
                                        TaskStatusDto.ChapterStatusDto.builder()
                                                .chapterNo(ch.getChapterNo())
                                                .status(ch.getStatus())
                                                .keyParse(ch.getKeyParse())
                                                .keyGen(ch.getKeyGen())
                                                .keyEval(ch.getKeyEval())
                                                .keyAgg(ch.getKeyAgg())
                                                .faithfulnessScore(ch.getFaithfulnessScore())
                                                .completenessScore(ch.getCompletenessScore())
                                                .concisenessRatio(ch.getConcisenessRatio())
                                                .rewriteRounds(
                                                        ch.getRewriteRounds() == null
                                                                ? 0
                                                                : ch.getRewriteRounds())
                                                .tokenUsage(
                                                        JsonColumns.readTree(
                                                                ch.getTokenUsageJson()))
                                                .elapsedMs(
                                                        ch.getElapsedMs() == null
                                                                ? 0L
                                                                : ch.getElapsedMs())
                                                .updatedAt(ch.getUpdatedAt())
                                                .build())
                        .toList();

        if (job != null) {
            if (TaskStatuses.isTerminal(job.getStatus())) {
                cacheEvictor.evictOnceForTerminalTask(
                        job.getBookId(), job.getTaskId(), job.getUpdatedAt());
            }
            return TaskStatusDto.builder()
                    .taskId(job.getTaskId())
                    .bookId(job.getBookId())
                    .jobType(job.getJobType())
                    .targetChapters(JsonColumns.readIntList(job.getTargetChaptersJson()))
                    .status(job.getStatus())
                    .mode(job.getMode())
                    .enableTrack2(Boolean.TRUE.equals(job.getEnableTrack2()))
                    .aggPromptVersion(job.getAggPromptVersion())
                    .forceRecompute(Boolean.TRUE.equals(job.getForceRecompute()))
                    .totalChapters(job.getTotalChapters() == null ? 0 : job.getTotalChapters())
                    .completedChapters(
                            job.getCompletedChapters() == null ? 0 : job.getCompletedChapters())
                    .errorMessage(job.getErrorMessage())
                    .createdAt(job.getCreatedAt())
                    .updatedAt(job.getUpdatedAt())
                    .finishedAt(job.getFinishedAt())
                    .chapters(chapterDtos)
                    .metrics(metrics)
                    .build();
        }
        // 兼容仅有 chapter_compile_tasks 的 Phase-1 任务：基于实际章节状态推导完成数与状态
        int completedCount =
                (int) chapters.stream().filter(c -> TaskStatuses.isReadable(c.getStatus())).count();
        String legacyStatus = deriveLegacyStatus(chapters, completedCount, metrics);
        LocalDateTime latestUpdated =
                chapters.stream()
                        .map(ChapterCompileTaskEntity::getUpdatedAt)
                        .filter(Objects::nonNull)
                        .max(LocalDateTime::compareTo)
                        .orElse(null);
        String legacyBookId = chapters.get(0).getBookId();
        if (TaskStatuses.isTerminal(legacyStatus)) {
            cacheEvictor.evictOnceForTerminalTask(legacyBookId, taskId, latestUpdated);
        }
        return TaskStatusDto.builder()
                .taskId(taskId)
                .bookId(legacyBookId)
                .jobType("LEGACY_TASK")
                .targetChapters(
                        chapters.stream().map(ChapterCompileTaskEntity::getChapterNo).toList())
                .status(legacyStatus)
                .mode("unknown")
                .enableTrack2(true)
                .aggPromptVersion("")
                .forceRecompute(false)
                .totalChapters(chapters.size())
                .completedChapters(completedCount)
                .updatedAt(latestUpdated)
                .chapters(chapterDtos)
                .metrics(metrics)
                .build();
    }

    public List<TaskSummaryItemDto> listBookTasks(String rawBookId, int limit) {
        String bookId = Ids.requireBookId(rawBookId);
        BookEntity book = bookService.requireBook(bookId);
        String canonicalBookId = book.getBookId();
        int safeLimit = Math.max(1, Math.min(200, limit));
        List<CompileJobEntity> jobs =
                compileJobMapper.selectList(
                        new LambdaQueryWrapper<CompileJobEntity>()
                                .eq(CompileJobEntity::getBookId, canonicalBookId)
                                .orderByDesc(CompileJobEntity::getCreatedAt)
                                .orderByDesc(CompileJobEntity::getId)
                                .last("LIMIT " + safeLimit));
        for (CompileJobEntity j : jobs) {
            if (TaskStatuses.isTerminal(j.getStatus())) {
                cacheEvictor.evictOnceForTerminalTask(
                        j.getBookId(), j.getTaskId(), j.getUpdatedAt());
            }
        }
        return jobs.stream()
                .map(
                        j ->
                                TaskSummaryItemDto.builder()
                                        .taskId(j.getTaskId())
                                        .bookId(j.getBookId())
                                        .jobType(j.getJobType())
                                        .targetChapters(
                                                JsonColumns.readIntList(j.getTargetChaptersJson()))
                                        .status(j.getStatus())
                                        .mode(j.getMode())
                                        .enableTrack2(Boolean.TRUE.equals(j.getEnableTrack2()))
                                        .aggPromptVersion(j.getAggPromptVersion())
                                        .forceRecompute(Boolean.TRUE.equals(j.getForceRecompute()))
                                        .totalChapters(
                                                j.getTotalChapters() == null
                                                        ? 0
                                                        : j.getTotalChapters())
                                        .completedChapters(
                                                j.getCompletedChapters() == null
                                                        ? 0
                                                        : j.getCompletedChapters())
                                        .errorMessage(j.getErrorMessage())
                                        .createdAt(j.getCreatedAt())
                                        .updatedAt(j.getUpdatedAt())
                                        .finishedAt(j.getFinishedAt())
                                        .build())
                .toList();
    }

    public AiHealthDto getAiHealth() {
        return pythonEngineClient.getHealth();
    }

    private void assertTaskOwnership(String taskId, String canonicalBookId) {
        CompileJobEntity existingJob =
                compileJobMapper.selectOne(
                        new LambdaQueryWrapper<CompileJobEntity>()
                                .select(CompileJobEntity::getBookId)
                                .eq(CompileJobEntity::getTaskId, taskId));
        if (existingJob != null
                && existingJob.getBookId() != null
                && !existingJob.getBookId().equalsIgnoreCase(canonicalBookId)) {
            throw new BizException(ErrorCode.TASK_OWNERSHIP_CONFLICT);
        }
        ChapterCompileTaskEntity existingCh =
                chapterCompileTaskMapper.selectOne(
                        new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                                .select(ChapterCompileTaskEntity::getBookId)
                                .eq(ChapterCompileTaskEntity::getTaskId, taskId)
                                .last("LIMIT 1"));
        if (existingCh != null
                && existingCh.getBookId() != null
                && !existingCh.getBookId().equalsIgnoreCase(canonicalBookId)) {
            throw new BizException(ErrorCode.TASK_OWNERSHIP_CONFLICT);
        }
    }

    private String requireReadableSource(BookEntity book) {
        String stored = book.getSourcePath();
        if (stored == null || stored.isBlank()) {
            throw new BizException(ErrorCode.SOURCE_FILE_MISSING);
        }
        Path resolved = bookService.resolveSourcePath(stored);
        if (resolved == null) {
            throw new BizException(ErrorCode.SOURCE_FILE_MISSING);
        }
        try {
            if (!Files.isRegularFile(resolved)) {
                throw new BizException(ErrorCode.SOURCE_FILE_MISSING);
            }
        } catch (BizException ex) {
            throw ex;
        } catch (Exception ex) {
            throw new BizException(ErrorCode.SOURCE_FILE_MISSING);
        }
        return stored.trim();
    }

    private static String deriveLegacyStatus(
            List<ChapterCompileTaskEntity> chapters,
            int completedCount,
            TelemetrySummaryDto metrics) {
        boolean hasFailed =
                chapters.stream().anyMatch(c -> "FAILED".equalsIgnoreCase(c.getStatus()));
        if (hasFailed) {
            return "FAILED";
        }
        boolean hasRunning = chapters.stream().anyMatch(c -> TaskStatuses.isActive(c.getStatus()));
        if (hasRunning) {
            return "RUNNING";
        }
        if (completedCount == 0) {
            String first = chapters.get(0).getStatus();
            return first == null || first.isBlank() ? "PENDING" : first;
        }
        if (completedCount < chapters.size()) {
            return "RUNNING";
        }
        return metrics.getDegradedChapters() > 0 ? "COMPLETED_DEGRADED" : "COMPLETED";
    }

    private static String blankToNull(String s) {
        return (s == null || s.isBlank()) ? null : s.trim();
    }
}
