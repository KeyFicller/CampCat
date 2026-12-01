#include "core/script/ccat_lexer.h"

#include <algorithm>
#include <cctype>

namespace campcat::ccat_lang {

Lexer::Lexer(std::string_view _source) : m_src(_source) { m_cur = next(); }

void Lexer::advance_cursor() {
    if (m_pos >= m_src.size()) {
        return;
    }
    if (m_src[m_pos] == '\n') {
        ++m_line;
        m_col = 1;
    } else {
        ++m_col;
    }
    ++m_pos;
}

char Lexer::peek_char(size_t _off) const {
    const size_t j = m_pos + _off;
    if (j >= m_src.size()) {
        return '\0';
    }
    return m_src[j];
}

void Lexer::skip_ws_and_comments() {
    for (;;) {
        while (m_pos < m_src.size() &&
               std::isspace(static_cast<unsigned char>(m_src[m_pos]))) {
            advance_cursor();
        }
        if (peek_char() == '/' && peek_char(1) == '/') {
            while (m_pos < m_src.size() && peek_char() != '\n') {
                advance_cursor();
            }
            continue;
        }
        break;
    }
}

Token Lexer::lex_string() {
    const int line = m_line;
    const int col = m_col;
    advance_cursor(); // opening "
    std::string buf;
    while (m_pos < m_src.size()) {
        char c = peek_char();
        if (c == '"') {
            advance_cursor();
            return Token{TokKind::Str, std::move(buf), line, col};
        }
        if (c == '\\' && peek_char(1) != '\0') {
            advance_cursor();
            char esc = peek_char();
            advance_cursor();
            if (esc == 'n') {
                buf.push_back('\n');
            } else if (esc == 't') {
                buf.push_back('\t');
            } else if (esc == '\\' || esc == '"') {
                buf.push_back(esc);
            } else {
                buf.push_back(esc);
            }
            continue;
        }
        buf.push_back(c);
        advance_cursor();
    }
    // Unterminated string literal: surface an error token (not a valid-looking
    // identifier) so the parser reports a real syntax error at this position.
    return Token{TokKind::Err, std::move(buf), line, col};
}

Token Lexer::lex_ident_or_kw() {
    const int line = m_line;
    const int col = m_col;
    std::string buf;
    while (m_pos < m_src.size()) {
        char c = peek_char();
        if (std::isalnum(static_cast<unsigned char>(c)) || c == '_' ||
            c == '.' || c == '-') {
            buf.push_back(c);
            advance_cursor();
        } else {
            break;
        }
    }
    const auto it = std::ranges::find(k_keywords, buf, &decltype(k_keywords)::value_type::first);
    const TokKind kind = it == k_keywords.end() ? TokKind::Ident : it->second;
    return Token{kind, std::move(buf), line, col};
}

Token Lexer::next() {
    skip_ws_and_comments();
    const int line = m_line;
    const int col = m_col;
    if (m_pos >= m_src.size()) {
        m_cur = Token{TokKind::Eof, {}, line, col};
        return m_cur;
    }
    char c = peek_char();
    switch (c) {
    case '(':
        advance_cursor();
        m_cur = Token{TokKind::LParen, "(", line, col};
        return m_cur;
    case ')':
        advance_cursor();
        m_cur = Token{TokKind::RParen, ")", line, col};
        return m_cur;
    case '{':
        advance_cursor();
        m_cur = Token{TokKind::LBrace, "{", line, col};
        return m_cur;
    case '}':
        advance_cursor();
        m_cur = Token{TokKind::RBrace, "}", line, col};
        return m_cur;
    case ';':
        advance_cursor();
        m_cur = Token{TokKind::Semi, ";", line, col};
        return m_cur;
    case ',':
        advance_cursor();
        m_cur = Token{TokKind::Comma, ",", line, col};
        return m_cur;
    case '=':
        advance_cursor();
        m_cur = Token{TokKind::Eq, "=", line, col};
        return m_cur;
    case '$':
        advance_cursor();
        m_cur = Token{TokKind::Dollar, "$", line, col};
        return m_cur;
    case '"':
        m_cur = lex_string();
        return m_cur;
    default:
        if (std::isalpha(static_cast<unsigned char>(c)) || c == '_' ||
            std::isdigit(static_cast<unsigned char>(c)) || c == '-' ||
            c == '.') {
            m_cur = lex_ident_or_kw();
            return m_cur;
        }
        std::string junk(1, c);
        advance_cursor();
        m_cur = Token{TokKind::Err, std::move(junk), line, col};
        return m_cur;
    }
}

} // namespace campcat::ccat_lang
