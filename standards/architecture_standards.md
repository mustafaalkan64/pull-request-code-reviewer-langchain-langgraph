# Repository Architecture Standards (ARCH)

## ARCH-001: Layered / Clean Architecture Boundaries
- Controller / API katmanı yalnızca HTTP isteğini alır, doğrular, Application/Service katmanına iletir ve DTO döner (`HIGH`).
- Controller içinde doğrudan `SqlConnection`, raw SQL sorgusu veya doğrudan dosya sistemi (`System.IO.File`) erişimi **yasaktır** (`HIGH`).
- Veri erişimi Repository / Data Access katmanında, iş kuralları Service/UseCase katmanında izole edilmelidir.

## ARCH-002: SOLID & Dependency Inversion (DIP)
- Üst seviye modüller somut altyapı sınıflarına (`SqlConnection`, `File`, concrete HTTP clients) doğrudan bağımlı olmamalı, soyutlamalara (`IUserRepository`, `IReportStorage`) bağımlı olmalıdır (`HIGH`).
- Her sınıf ve metot tek bir sorumluluğa (SRP) sahip olmalıdır; arama ve rapor dışa aktarma gibi farklı sorumluluklar ayrıştırılmalıdır.

## ARCH-003: API Contract & DTO Discipline
- Anonim nesneler (`new { Id = ..., PasswordHash = ... }`) API yanıtı olarak döndürülmemelidir; tipli, versiyonlanabilir Response DTO'lar kullanılmalıdır (`MEDIUM`).
- Breaking API signature değişiklikleri (ör. zorunlu parametre ekleme, dönüş tipi değiştirme) geriye dönük uyumluluk açısından incelenmelidir.

## ARCH-004: Configuration & Externalization
- Dosya yolları (`/var/app/reports`), bağlantı ayarları ve harici URL'ler kod içine gömülmemeli; Options / Settings pattern ile konfigürasyondan enjekte edilmelidir (`MEDIUM`).
