//! Comment & trailing-comma stripper for Waybar/NC-UI JSONC config files.

pub fn strip_jsonc_comments(input: &str) -> String {
    let bytes = input.as_bytes();
    let n = bytes.len();
    let mut no_comments = Vec::with_capacity(n);
    let mut i = 0;
    let mut in_str = false;
    let mut escaped = false;

    while i < n {
        let b = bytes[i];
        if in_str {
            no_comments.push(b);
            if escaped {
                escaped = false;
            } else if b == b'\\' {
                escaped = true;
            } else if b == b'"' {
                in_str = false;
            }
            i += 1;
            continue;
        }
        if b == b'"' {
            in_str = true;
            no_comments.push(b);
            i += 1;
        } else if b == b'/' && i + 1 < n && bytes[i + 1] == b'/' {
            i += 2;
            while i < n && bytes[i] != b'\n' {
                i += 1;
            }
        } else if b == b'/' && i + 1 < n && bytes[i + 1] == b'*' {
            i += 2;
            while i + 1 < n && !(bytes[i] == b'*' && bytes[i + 1] == b'/') {
                if bytes[i] == b'\n' {
                    no_comments.push(b'\n');
                }
                i += 1;
            }
            i = (i + 2).min(n);
        } else {
            no_comments.push(b);
            i += 1;
        }
    }

    // Second pass: drop trailing commas before '}' or ']'.
    let m = no_comments.len();
    let mut out = Vec::with_capacity(m);
    let mut j = 0;
    in_str = false;
    escaped = false;
    while j < m {
        let b = no_comments[j];
        if in_str {
            out.push(b);
            if escaped {
                escaped = false;
            } else if b == b'\\' {
                escaped = true;
            } else if b == b'"' {
                in_str = false;
            }
            j += 1;
            continue;
        }
        if b == b'"' {
            in_str = true;
            out.push(b);
            j += 1;
        } else if b == b',' {
            let mut k = j + 1;
            while k < m && matches!(no_comments[k], b' ' | b'\t' | b'\r' | b'\n') {
                k += 1;
            }
            if k < m && matches!(no_comments[k], b'}' | b']') {
                j += 1;
                continue;
            }
            out.push(b);
            j += 1;
        } else {
            out.push(b);
            j += 1;
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

pub fn parse_jsonc(input: &str) -> Result<serde_json::Value, serde_json::Error> {
    serde_json::from_str(&strip_jsonc_comments(input))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strips_comments_and_trailing_commas() {
        let src = r#"{
            // line comment with "quotes"
            "url": "https://example.com//keep/*ok*/",
            /* multi
               line */
            "arr": [1, 2, 3,],
        }"#;
        let v = parse_jsonc(src).unwrap();
        assert_eq!(v["url"], "https://example.com//keep/*ok*/");
        assert_eq!(v["arr"][2], 3);
    }
}
