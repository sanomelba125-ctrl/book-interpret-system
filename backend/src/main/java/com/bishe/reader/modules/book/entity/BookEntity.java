package com.bishe.reader.modules.book.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import java.time.LocalDateTime;
import lombok.Data;

/** books：图书元数据与版权策略（sourcePath 仅服务端内部使用，严禁直接下发客户端）。 */
@Data
@TableName("books")
public class BookEntity {
    @TableId(type = IdType.AUTO)
    private Long id;

    private String bookId;
    private String title;
    private String author;
    private String copyrightPolicy;
    private String sourcePath;
    private Integer totalChapters;
    private LocalDateTime createdAt;
}
