package com.bishe.reader.modules.book.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

/** book_chapters：章节元数据（由 Python 解析入库）。 */
@Data
@TableName("book_chapters")
public class BookChapterEntity {
    @TableId(type = IdType.AUTO)
    private Long id;

    private String bookId;
    private Integer chapterNo;
    private String chapterTitle;
    private Integer sectionCount;
    private Integer paraCount;
    private Integer charCount;
}
