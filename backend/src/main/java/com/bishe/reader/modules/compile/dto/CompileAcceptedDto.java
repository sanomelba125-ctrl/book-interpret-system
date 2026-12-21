package com.bishe.reader.modules.compile.dto;

import com.fasterxml.jackson.annotation.JsonInclude;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class CompileAcceptedDto {
    private String taskId;
    private String bookId;
    private String jobType;
    private String status;

    @JsonInclude(JsonInclude.Include.NON_NULL)
    private Integer chapterNo;
}
