#pragma once
// Deliberately small JSON reader for a bounded startup configuration, not a
// packet-path dependency. Duplicate keys, malformed numbers and wrong types
// are errors; a numeric ID must never be silently coerced from a string.
#include <charconv>
#include <cmath>
#include <cstdint>
#include <locale>
#include <map>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace vlg::config_json {
struct Value {
    enum Kind { object, array, string, number, boolean, null } kind = null;
    std::map<std::string, Value> fields;
    std::vector<Value> items;
    std::string scalar;

    const Value& field(const std::string& key) const {
        if (kind != object || !fields.count(key)) throw std::invalid_argument("missing field: " + key);
        return fields.at(key);
    }
    const std::vector<Value>& elements() const {
        if (kind != array) throw std::invalid_argument("expected array");
        return items;
    }
    const std::string& str() const {
        if (kind != string) throw std::invalid_argument("expected string");
        return scalar;
    }
    bool flag() const {
        if (kind != boolean) throw std::invalid_argument("expected boolean");
        return scalar == "true";
    }
    std::uint64_t uint(std::uint64_t lo, std::uint64_t hi) const {
        std::uint64_t n = 0;
        auto parsed = std::from_chars(scalar.data(), scalar.data()+scalar.size(), n);
        if (kind != number || parsed.ec != std::errc{} || parsed.ptr != scalar.data()+scalar.size() ||
            n < lo || n > hi) throw std::invalid_argument("integer out of range: " + scalar);
        return n;
    }
    double real(double lo, double hi) const {
        std::istringstream in(scalar);
        in.imbue(std::locale::classic());
        double n = 0;
        if (kind != number || !(in >> n) || in.peek() != std::char_traits<char>::eof() ||
            !std::isfinite(n) || n < lo || n > hi) throw std::invalid_argument("number out of range: " + scalar);
        return n;
    }
};

class Parser {
public:
    explicit Parser(std::string_view text) : s(text) {}
    Value parse() {
        if (s.size() > 512*1024) fail("configuration exceeds 512 KiB");
        auto v = value(0);
        space();
        if (i != s.size()) fail("trailing input");
        return v;
    }
private:
    std::string_view s;
    std::size_t i = 0;
    [[noreturn]] void fail(const char* msg) const {
        throw std::invalid_argument("JSON byte " + std::to_string(i) + ": " + msg);
    }
    char peek() const { return i < s.size() ? s[i] : '\0'; }
    void space() { while (i < s.size() && (s[i]==' ' || s[i]=='\n' || s[i]=='\r' || s[i]=='\t')) ++i; }
    bool take(char c) { if (i < s.size() && s[i]==c) { ++i; return true; } return false; }
    void expect(char c) { if (!take(c)) fail("unexpected token"); }
    static bool digit(char c) { return c >= '0' && c <= '9'; }
    void digits() { if (!digit(peek())) fail("expected digit"); while (digit(peek())) ++i; }
    unsigned hex4() {
        unsigned n=0;
        for (int k=0;k<4;++k) {
            const char c=peek();
            if (digit(c)) n=n*16+(c-'0');
            else if (c>='a' && c<='f') n=n*16+(c-'a'+10);
            else if (c>='A' && c<='F') n=n*16+(c-'A'+10);
            else fail("invalid unicode escape");
            ++i;
        }
        return n;
    }
    static void utf8(std::string& out, unsigned cp) {
        if (cp <= 0x7f) out+=static_cast<char>(cp);
        else {
            if (cp <= 0x7ff) out+=static_cast<char>(0xc0|(cp>>6));
            else {
                if (cp<=0xffff) out+=static_cast<char>(0xe0|(cp>>12));
                else { out+=static_cast<char>(0xf0|(cp>>18)); out+=static_cast<char>(0x80|((cp>>12)&63)); }
                out+=static_cast<char>(0x80|((cp>>6)&63));
            }
            out+=static_cast<char>(0x80|(cp&63));
        }
    }
    std::string quoted() {
        expect('"');
        std::string out;
        while (!take('"')) {
            if (i == s.size() || static_cast<unsigned char>(s[i]) < 0x20) fail("invalid string");
            char c=s[i++];
            if (c!='\\') { out+=c; continue; }
            if (i==s.size()) fail("dangling escape");
            switch (c=s[i++]) {
            case '"': case '\\': case '/': out+=c; break;
            case 'b': out+='\b'; break; case 'f': out+='\f'; break;
            case 'n': out+='\n'; break; case 't': out+='\t'; break; case 'r': out+='\r'; break;
            case 'u': {
                unsigned cp=hex4();
                if (cp>=0xd800 && cp<=0xdbff) {
                    expect('\\'); expect('u'); unsigned low=hex4();
                    if (low<0xdc00 || low>0xdfff) fail("invalid surrogate pair");
                    cp=0x10000+((cp-0xd800)<<10)+(low-0xdc00);
                } else if (cp>=0xdc00 && cp<=0xdfff) fail("unpaired surrogate");
                utf8(out,cp); break;
            }
            default: fail("unknown escape");
            }
        }
        return out;
    }
    Value value(unsigned depth) {
        space();
        if (depth>24 || i==s.size()) fail("missing or deeply nested value");
        Value v;
        if (take('{')) {
            v.kind=Value::object; space();
            if (!take('}')) {
                do {
                    space(); auto key=quoted(); space(); expect(':');
                    if (!v.fields.emplace(std::move(key),value(depth+1)).second) fail("duplicate key");
                    space();
                } while (take(','));
                expect('}');
            }
        } else if (take('[')) {
            v.kind=Value::array; space();
            if (!take(']')) {
                do { v.items.push_back(value(depth+1)); space(); } while (take(','));
                expect(']');
            }
        } else if (peek()=='"') { v.kind=Value::string; v.scalar=quoted(); }
        else if (peek()=='t' || peek()=='f' || peek()=='n') {
            const std::string literal=peek()=='t'?"true":peek()=='f'?"false":"null";
            if (s.substr(i,literal.size())!=literal) fail("bad literal");
            i+=literal.size(); v.kind=literal=="null"?Value::null:Value::boolean; v.scalar=literal;
        } else {
            const auto start=i; take('-');
            if (!take('0')) digits();
            if (take('.')) digits();
            if (take('E') || take('e')) { if (!take('+')) take('-'); digits(); }
            v.kind=Value::number; v.scalar=std::string(s.substr(start,i-start));
        }
        return v;
    }
};
} // namespace vlg::config_json
