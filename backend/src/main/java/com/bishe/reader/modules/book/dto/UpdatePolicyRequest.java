package com.bishe.reader.modules.book.dto;

import jakarta.validation.constraints.NotBlank;
import lombok.Data;

@Data
public class UpdatePolicyRequest {
    @NotBlank(message = "copyrightPolicy 不能为空")
    private String copyrightPolicy;
}
