# Repository Testing & Verification Standards (TEST)

## TEST-001: Unit Test Coverage for Business & Controller Logic
- Yeni eklenen veya davranışı değiştirilen her endpoint ve servis metodu için birim test (unit test) yazılmalıdır (`HIGH`).
- Testler hem mutlu yolu (happy path) hem de sınır durumlarını (null/boş girdi, bulunamayan kayıt, yetkisiz erişim) kapsamalıdır.

## TEST-002: Security Regression Tests
- Güvenlik kritik alanlarda (arama sorguları, dosya indirme/dışa aktarma, kimlik doğrulama) kötü niyetli girdilere karşı negatif testler bulunmalıdır:
  - SQL Injection payload testleri (ör. `' OR '1'='1`)
  - Path Traversal payload testleri (ör. `../../etc/passwd`)
  - Hassas alanların (`PasswordHash`) yanıtta yer almadığını doğrulayan assertion'lar (`HIGH`).

## TEST-003: Testability & Mocking
- Test edilebilirlik için dış bağımlılıklar (DB, dosya sistemi, saat, harici API) arayüz üzerinden enjekte edilmeli; doğrudan statik `File.ReadAllText` veya `new SqlCommand` çağrıları yerine mock'lanabilir servisler kullanılmalıdır (`MEDIUM`).

## TEST-004: Resource & Error Path Verification
- Hata senaryolarında kaynakların (`IDisposable` / context manager) düzgün kapatıldığı ve uygun hata kodlarının dönüldüğü testlerle doğrulanmalıdır (`MEDIUM`).
