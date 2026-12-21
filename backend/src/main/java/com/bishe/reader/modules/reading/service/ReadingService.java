package com.bishe.reader.modules.reading.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bishe.reader.common.cache.BookCacheEvictor;
import com.bishe.reader.common.config.CacheConfig;
import com.bishe.reader.common.exception.BizException;
import com.bishe.reader.common.exception.ErrorCode;
import com.bishe.reader.common.policy.CopyrightGuard;
import com.bishe.reader.common.policy.CopyrightPolicy;
import com.bishe.reader.common.util.Ids;
import com.bishe.reader.common.util.JsonColumns;
import com.bishe.reader.common.util.TaskStatuses;
import com.bishe.reader.modules.book.entity.BookChapterEntity;
import com.bishe.reader.modules.book.entity.BookEntity;
import com.bishe.reader.modules.book.entity.BookParagraphEntity;
import com.bishe.reader.modules.book.mapper.BookChapterMapper;
import com.bishe.reader.modules.book.mapper.BookParagraphMapper;
import com.bishe.reader.modules.book.service.BookService;
import com.bishe.reader.modules.compile.entity.ChapterCompileTaskEntity;
import com.bishe.reader.modules.compile.mapper.ChapterCompileTaskMapper;
import com.bishe.reader.modules.reading.dto.ChapterParagraphsDto;
import com.bishe.reader.modules.reading.dto.ChapterReadingDto;
import com.bishe.reader.modules.reading.dto.ParagraphPreviewDto;
import com.bishe.reader.modules.reading.entity.CritiqueCardEntity;
import com.bishe.reader.modules.reading.entity.InterpretationBlockEntity;
import com.bishe.reader.modules.reading.mapper.CritiqueCardMapper;
import com.bishe.reader.modules.reading.mapper.InterpretationBlockMapper;
import com.fasterxml.jackson.core.type.TypeReference;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import org.springframework.stereotype.Service;

/** 静态阅读资产只读分发（内置 Caffeine 规范化缓存键与版权沙箱硬护栏）。 */
@Service
public class ReadingService {

    private static final TypeReference<List<ChapterReadingDto.RecallLinkDto>> RECALL_LINKS_TYPE =
            new TypeReference<>() {};
    private static final TypeReference<List<ChapterReadingDto.EvidenceDto>> EVIDENCES_TYPE =
            new TypeReference<>() {};

    private final BookService bookService;
    private final BookChapterMapper bookChapterMapper;
    private final BookParagraphMapper bookParagraphMapper;
    private final ChapterCompileTaskMapper chapterCompileTaskMapper;
    private final InterpretationBlockMapper interpretationBlockMapper;
    private final CritiqueCardMapper critiqueCardMapper;
    private final BookCacheEvictor cacheEvictor;

    public ReadingService(
            BookService bookService,
            BookChapterMapper bookChapterMapper,
            BookParagraphMapper bookParagraphMapper,
            ChapterCompileTaskMapper chapterCompileTaskMapper,
            InterpretationBlockMapper interpretationBlockMapper,
            CritiqueCardMapper critiqueCardMapper,
            BookCacheEvictor cacheEvictor) {
        this.bookService = bookService;
        this.bookChapterMapper = bookChapterMapper;
        this.bookParagraphMapper = bookParagraphMapper;
        this.chapterCompileTaskMapper = chapterCompileTaskMapper;
        this.interpretationBlockMapper = interpretationBlockMapper;
        this.critiqueCardMapper = critiqueCardMapper;
        this.cacheEvictor = cacheEvictor;
    }

    public ChapterReadingDto getChapterReading(String bookId, int chapterNo, String taskId) {
        String validBookId = Ids.requireBookId(bookId);
        int validChapterNo = Ids.requireChapterNo(chapterNo);
        String validTaskId = Ids.optionalTaskId(taskId);
        String cacheKey =
                validBookId
                        + ":"
                        + validChapterNo
                        + ":"
                        + (validTaskId == null ? "latest" : validTaskId);
        return cacheEvictor.getOrCompute(
                CacheConfig.CHAPTER_READING,
                cacheKey,
                validBookId,
                () -> loadChapterReading(validBookId, validChapterNo, validTaskId));
    }

    private ChapterReadingDto loadChapterReading(
            String validBookId, int validChapterNo, String validTaskId) {
        BookEntity book = bookService.requireBook(validBookId);
        String canonicalBookId = book.getBookId();
        CopyrightPolicy policy = CopyrightPolicy.fromDbValue(book.getCopyrightPolicy());
        boolean restricted = policy == CopyrightPolicy.RESTRICTED_SANDBOX;

        ChapterCompileTaskEntity task =
                resolveChapterTask(canonicalBookId, validChapterNo, validTaskId);
        if (task == null || !TaskStatuses.isReadable(task.getStatus())) {
            throw new BizException(ErrorCode.READING_NOT_READY);
        }
        String resolvedTaskId = task.getTaskId();

        List<InterpretationBlockEntity> blockRows =
                interpretationBlockMapper.selectList(
                        new LambdaQueryWrapper<InterpretationBlockEntity>()
                                .eq(InterpretationBlockEntity::getTaskId, resolvedTaskId)
                                .eq(InterpretationBlockEntity::getBookId, canonicalBookId)
                                .eq(InterpretationBlockEntity::getChapterNo, validChapterNo)
                                .orderByAsc(InterpretationBlockEntity::getSeqNo));
        if (blockRows.isEmpty()) {
            throw new BizException(ErrorCode.READING_NOT_READY);
        }

        List<CritiqueCardEntity> cardRows =
                critiqueCardMapper.selectList(
                        new LambdaQueryWrapper<CritiqueCardEntity>()
                                .eq(CritiqueCardEntity::getTaskId, resolvedTaskId)
                                .eq(CritiqueCardEntity::getBookId, canonicalBookId)
                                .eq(CritiqueCardEntity::getChapterNo, validChapterNo)
                                .orderByAsc(CritiqueCardEntity::getCardId));

        BookChapterEntity chapterMeta =
                bookChapterMapper.selectOne(
                        new LambdaQueryWrapper<BookChapterEntity>()
                                .eq(BookChapterEntity::getBookId, canonicalBookId)
                                .eq(BookChapterEntity::getChapterNo, validChapterNo));

        TreeSet<Integer> chapterNumbers = resolveChapterNavigationSet(canonicalBookId);
        Integer prevChapterNo = chapterNumbers.lower(validChapterNo);
        Integer nextChapterNo = chapterNumbers.higher(validChapterNo);

        int degradedBlockCount = 0;
        List<ChapterReadingDto.BlockDto> blocks =
                blockRows.stream()
                        .map(
                                b ->
                                        ChapterReadingDto.BlockDto.builder()
                                                .blockId(b.getBlockId())
                                                .seqNo(b.getSeqNo() == null ? 0 : b.getSeqNo())
                                                .blockType(b.getBlockType())
                                                .content(b.getContent())
                                                .citedParaIds(
                                                        JsonColumns.readStringList(
                                                                b.getCitedParaIdsJson()))
                                                // 防御性硬限：所有短引文输出强制 <= 100 字符（含省略号）
                                                .shortQuotes(
                                                        CopyrightGuard.sanitizeQuotes(
                                                                JsonColumns.readStringList(
                                                                        b.getShortQuotesJson())))
                                                .recallLinks(
                                                        JsonColumns.readList(
                                                                b.getRecallLinksJson(),
                                                                RECALL_LINKS_TYPE))
                                                .degradedToQuote(
                                                        Boolean.TRUE.equals(
                                                                b.getDegradedToQuote()))
                                                .rewriteRound(
                                                        b.getRewriteRound() == null
                                                                ? 0
                                                                : b.getRewriteRound())
                                                .build())
                        .toList();
        for (ChapterReadingDto.BlockDto b : blocks) {
            if (b.isDegradedToQuote()) {
                degradedBlockCount++;
            }
        }

        List<ChapterReadingDto.CritiqueCardDto> cards =
                cardRows.stream()
                        .map(
                                c ->
                                        ChapterReadingDto.CritiqueCardDto.builder()
                                                .cardId(c.getCardId())
                                                .claimText(c.getClaimText())
                                                .argumentSkeleton(
                                                        JsonColumns.readObject(
                                                                c.getSkeletonJson(),
                                                                ChapterReadingDto
                                                                        .ArgumentSkeletonDto.class))
                                                .verdict(c.getVerdict())
                                                .reasoning(c.getReasoning())
                                                .evidences(
                                                        JsonColumns.readList(
                                                                c.getEvidencesJson(),
                                                                EVIDENCES_TYPE))
                                                .build())
                        .toList();

        return ChapterReadingDto.builder()
                .bookId(canonicalBookId)
                .bookTitle(book.getTitle())
                .copyrightPolicy(policy.name())
                .restricted(restricted)
                .taskId(resolvedTaskId)
                .chapterNo(validChapterNo)
                .chapterTitle(chapterMeta != null ? chapterMeta.getChapterTitle() : "")
                .sectionCount(
                        chapterMeta != null && chapterMeta.getSectionCount() != null
                                ? chapterMeta.getSectionCount()
                                : 0)
                .paraCount(
                        chapterMeta != null && chapterMeta.getParaCount() != null
                                ? chapterMeta.getParaCount()
                                : 0)
                .charCount(
                        chapterMeta != null && chapterMeta.getCharCount() != null
                                ? chapterMeta.getCharCount()
                                : 0)
                .prevChapterNo(prevChapterNo)
                .nextChapterNo(nextChapterNo)
                .degradedBlockCount(degradedBlockCount)
                .status(task.getStatus())
                .faithfulnessScore(task.getFaithfulnessScore())
                .completenessScore(task.getCompletenessScore())
                .concisenessRatio(task.getConcisenessRatio())
                .rewriteRounds(task.getRewriteRounds() == null ? 0 : task.getRewriteRounds())
                .blocks(blocks)
                .critiqueCards(cards)
                .build();
    }

    public ParagraphPreviewDto getParagraphPreview(String bookId, String paraId) {
        String validBookId = Ids.requireBookId(bookId);
        String validParaId = Ids.requireParaId(paraId);
        String cacheKey = validBookId + ":" + validParaId;
        return cacheEvictor.getOrCompute(
                CacheConfig.PARAGRAPH_PREVIEW,
                cacheKey,
                validBookId,
                () -> loadParagraphPreview(validBookId, validParaId));
    }

    private ParagraphPreviewDto loadParagraphPreview(String validBookId, String validParaId) {
        BookEntity book = bookService.requireBook(validBookId);
        String canonicalBookId = book.getBookId();
        CopyrightPolicy policy = CopyrightPolicy.fromDbValue(book.getCopyrightPolicy());
        boolean restricted = policy == CopyrightPolicy.RESTRICTED_SANDBOX;

        BookParagraphEntity para =
                bookParagraphMapper.selectOne(
                        new LambdaQueryWrapper<BookParagraphEntity>()
                                .eq(BookParagraphEntity::getBookId, canonicalBookId)
                                .eq(BookParagraphEntity::getParaId, validParaId));
        if (para == null) {
            throw new BizException(ErrorCode.PARAGRAPH_NOT_FOUND);
        }

        return ParagraphPreviewDto.builder()
                .bookId(canonicalBookId)
                .chapterNo(para.getChapterNo())
                .sectionNo(para.getSectionNo())
                .paraId(para.getParaId())
                .copyrightPolicy(policy.name())
                .restricted(restricted)
                .shortQuote(CopyrightGuard.truncateQuote(para.getText()))
                // 受限沙箱策略下绝不下发全文，避免 recall_link 越权读取
                .fullText(restricted ? null : para.getText())
                .charLen(para.getCharLen() == null ? 0 : para.getCharLen())
                .build();
    }

    public ChapterParagraphsDto getChapterParagraphs(String rawBookId, Integer rawChapterNo) {
        String bookId = Ids.requireBookId(rawBookId);
        int chapterNo = Ids.requireChapterNo(rawChapterNo);
        BookEntity book = bookService.requireBook(bookId);
        String canonicalBookId = book.getBookId();
        CopyrightGuard.assertFullTextAllowed(book.getCopyrightPolicy());

        List<BookParagraphEntity> rows =
                bookParagraphMapper.selectList(
                        new LambdaQueryWrapper<BookParagraphEntity>()
                                .eq(BookParagraphEntity::getBookId, canonicalBookId)
                                .eq(BookParagraphEntity::getChapterNo, chapterNo)
                                .orderByAsc(BookParagraphEntity::getSectionNo)
                                .orderByAsc(BookParagraphEntity::getId));
        if (rows.isEmpty()) {
            throw new BizException(ErrorCode.CHAPTER_NOT_FOUND);
        }
        return ChapterParagraphsDto.builder()
                .bookId(canonicalBookId)
                .chapterNo(chapterNo)
                .copyrightPolicy(CopyrightPolicy.fromDbValue(book.getCopyrightPolicy()).name())
                .paragraphs(
                        rows.stream()
                                .map(
                                        p ->
                                                ChapterParagraphsDto.ParagraphItemDto.builder()
                                                        .paraId(p.getParaId())
                                                        .sectionNo(p.getSectionNo())
                                                        .text(p.getText())
                                                        .charLen(
                                                                p.getCharLen() == null
                                                                        ? 0
                                                                        : p.getCharLen())
                                                        .build())
                                .toList())
                .build();
    }

    private TreeSet<Integer> resolveChapterNavigationSet(String canonicalBookId) {
        TreeSet<Integer> chapters = new TreeSet<>();
        List<ChapterCompileTaskEntity> taskRows =
                chapterCompileTaskMapper.selectList(
                        new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                                .select(
                                        ChapterCompileTaskEntity::getId,
                                        ChapterCompileTaskEntity::getTaskId,
                                        ChapterCompileTaskEntity::getChapterNo,
                                        ChapterCompileTaskEntity::getUpdatedAt)
                                .eq(ChapterCompileTaskEntity::getBookId, canonicalBookId)
                                .in(
                                        ChapterCompileTaskEntity::getStatus,
                                        TaskStatuses.READABLE_CHAPTER_STATUSES)
                                .orderByDesc(ChapterCompileTaskEntity::getUpdatedAt)
                                .orderByDesc(ChapterCompileTaskEntity::getId));
        Map<Integer, String> latestTaskByChapter = new HashMap<>();
        for (ChapterCompileTaskEntity t : taskRows) {
            if (t.getChapterNo() != null && t.getTaskId() != null) {
                latestTaskByChapter.putIfAbsent(t.getChapterNo(), t.getTaskId());
            }
        }
        if (latestTaskByChapter.isEmpty()) {
            return chapters;
        }
        Set<String> taskIds = new HashSet<>(latestTaskByChapter.values());
        List<InterpretationBlockEntity> blocks =
                interpretationBlockMapper.selectList(
                        new LambdaQueryWrapper<InterpretationBlockEntity>()
                                .select(
                                        InterpretationBlockEntity::getTaskId,
                                        InterpretationBlockEntity::getChapterNo)
                                .eq(InterpretationBlockEntity::getBookId, canonicalBookId)
                                .in(InterpretationBlockEntity::getTaskId, taskIds));
        for (InterpretationBlockEntity b : blocks) {
            if (b.getChapterNo() != null && b.getTaskId() != null) {
                String expectedTaskId = latestTaskByChapter.get(b.getChapterNo());
                if (b.getTaskId().equals(expectedTaskId)) {
                    chapters.add(b.getChapterNo());
                }
            }
        }
        return chapters;
    }

    private ChapterCompileTaskEntity resolveChapterTask(
            String canonicalBookId, int chapterNo, String explicitTaskId) {
        if (explicitTaskId != null) {
            return chapterCompileTaskMapper.selectOne(
                    new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                            .eq(ChapterCompileTaskEntity::getTaskId, explicitTaskId)
                            .eq(ChapterCompileTaskEntity::getBookId, canonicalBookId)
                            .eq(ChapterCompileTaskEntity::getChapterNo, chapterNo));
        }
        // 仅取可读的 COMPLETED* / EVALUATED_* 任务，绝不返回 PARSED/FAILED 避免空读缓存投毒
        return chapterCompileTaskMapper.selectOne(
                new LambdaQueryWrapper<ChapterCompileTaskEntity>()
                        .eq(ChapterCompileTaskEntity::getBookId, canonicalBookId)
                        .eq(ChapterCompileTaskEntity::getChapterNo, chapterNo)
                        .in(
                                ChapterCompileTaskEntity::getStatus,
                                TaskStatuses.READABLE_CHAPTER_STATUSES)
                        .orderByDesc(ChapterCompileTaskEntity::getUpdatedAt)
                        .orderByDesc(ChapterCompileTaskEntity::getId)
                        .last("LIMIT 1"));
    }
}
