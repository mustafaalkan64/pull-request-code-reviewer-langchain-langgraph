# Company Architecture Decision Records (ADR)

## ADR-001: Repository & Storage Abstraction Over Direct Infrastructure Access
- **Status:** Accepted
- **Decision:** HTTP Controller ve Endpoint sınıfları veritabanı sürücüleri (`SqlConnection`, `psycopg2`, raw SQL) veya doğrudan dosya sistemi (`System.IO.File`, `open()`) ile haberleşemez.
- **Consequences:** Tüm veri erişimi `Repository`, tüm dosya okuma/yazma işlemleri `StorageService` arayüzleri üzerinden enjekte edilir. Bu karar test edilebilirliği ve güvenlik denetimini merkezileştirir (`HIGH`).

## ADR-002: Strict DTO Boundary for External APIs
- **Status:** Accepted
- **Decision:** Harici API endpoint'leri asla veritabanı entity'si veya anonim nesne döndüremez; her endpoint için açıkça tanımlanmış, hassas alanlardan (`PasswordHash`, internal tokens) arındırılmış bir Response DTO zorunludur (`CRITICAL`).

## ADR-003: Mandatory Asynchronous I/O on Request Path
- **Status:** Accepted
- **Decision:** Tüm web API istek yollarında (DB sorgusu, dosya okuma, harici HTTP çağrısı) thread-pool tükenmesini önlemek için `async`/`await` kullanımı zorunludur. Senkron I/O regresyonları PR aşamasında engellenir (`HIGH`).

## ADR-004: Zero-Trust Authorization & Secret Externalization
- **Status:** Accepted
- **Decision:** Admin veya veri dışa aktarma (`export`) endpoint'leri varsayılan olarak kapalıdır (`deny-by-default`) ve merkezi Auth/RBAC katmanı ile korunur. Kaynak kodda hardcoded secret bulunması merge blocker sebebidir (`CRITICAL`).
