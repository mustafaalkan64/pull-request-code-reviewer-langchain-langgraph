# Repository Security Standards (SEC)

## SEC-001: SQL Injection Prevention
- Tüm veritabanı sorguları **parametreli sorgular** (`@param`, `?`, ORM query builder) ile yazılmalıdır.
- String interpolation (`$"SELECT ... {userInput}"`, f-string veya `+` ile SQL birleştirme) **KESİNLİKLE YASAKTIR** (`CRITICAL`).

## SEC-002: Secrets & Credentials Management
- API key, token, parola, connection string veya private key değerleri kaynak kodda hardcoded olarak bulunamaz (`CRITICAL`).
- Tüm gizli bilgiler environment variable, secret manager veya vault üzerinden okunmalıdır.
- Hassas değerler (API key, token, parola, PII) kesinlikle loglanmamalı veya `Console.WriteLine` / `print` çıktısına basılmamalıdır (`HIGH`).

## SEC-003: Path Traversal & File System Access
- Kullanıcıdan gelen dosya adları doğrudan `Path.Combine`, `os.path.join` veya dosya okuma API'lerine geçirilemez (`CRITICAL`).
- Dosya adları allowlist ile doğrulanmalı, canonical path (`realpath` / `GetFullPath`) baz dizin altında olduğu kontrol edilmelidir.

## SEC-004: Sensitive Data Exposure
- `PasswordHash`, salt, session secret, internal stack trace veya gereksiz PII alanları API response DTO'larına dahil edilmemelidir (`CRITICAL`).
- Her endpoint yalnızca istemcinin ihtiyaç duyduğu alanları içeren açık bir Response DTO dönmelidir.

## SEC-005: Authentication & Authorization
- Admin veya veri dışa aktarma (`export`) gibi kritik endpoint'lerde açık kimlik doğrulama ve rol bazlı yetkilendirme (`[Authorize]`, RBAC middleware) zorunludur (`HIGH`).
- Hardcoded admin secret karşılaştırmaları kullanılamaz; sabit zamanlı (`constant-time`) karşılaştırma ve standart auth mekanizması kullanılmalıdır.
