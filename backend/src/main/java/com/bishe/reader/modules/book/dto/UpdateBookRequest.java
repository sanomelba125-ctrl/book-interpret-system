package com.bishe.reader.modules.book.dto;

import jakarta.validation.constraints.Size;
import lombok.Data;

/** 编辑图书基础元数据（标题 / 作者），不重新上传文件。 */
@Data
public class UpdateBookRequest {
    @Size(max = 255, message = "title 长度不能超过 255")
    private String title;

    @Size(max = 128, message = "author 长度不能超过 128")
    private String author;
}
