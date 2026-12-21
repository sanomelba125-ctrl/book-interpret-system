package com.bishe.reader.modules.book.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.bishe.reader.modules.book.entity.BookEntity;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;

@Mapper
public interface BookMapper extends BaseMapper<BookEntity> {

    @Select(
            "SELECT id, book_id, title, author, copyright_policy, source_path, total_chapters, created_at "
                    + "FROM books WHERE book_id = #{bookId} FOR UPDATE")
    BookEntity selectByBookIdForUpdate(@Param("bookId") String bookId);
}
