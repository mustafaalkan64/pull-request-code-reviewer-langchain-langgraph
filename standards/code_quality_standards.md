# Repository Code Quality Standards (QUAL)

## QUAL-001: Async/Await & Non-Blocking I/O
- Veritabanı, dosya sistemi ve ağ çağrıları `async`/`await` ile asenkron yapılmalıdır.
- Mevcut `async` metotları senkron hale (`ExecuteReader`, `File.ReadAllText`, `.Result`, `.Wait()`) dönüştürmek **yasaktır** (`HIGH`).
- Uzun süren I/O işlemlerine `CancellationToken` veya timeout aktarılmalıdır.

## QUAL-002: Resource Management & Disposables
- Veritabanı bağlantıları (`SqlConnection`), `SqlCommand`, `SqlDataReader`, dosya stream'leri ve HTTP istemcileri mutlaka `using` / `with` (context manager) blokları içinde yönetilmelidir (`HIGH`).
- Bağlantı sızıntısına (connection leak) yol açan açık bırakılmış reader/connection kullanımları kabul edilmez.

## QUAL-003: Code Smells, Dead Code & Naming
- Kullanılmayan değişkenler, geçici debug kodları (`Console.WriteLine`, `print`), magic string/number'lar ve yorum satırına alınmış ölü kodlar PR'da bırakılamaz (`MEDIUM`).
- Adlandırma kuralları dil standartlarına (C# için `camelCase`/`PascalCase`, Python için `snake_case`/`PascalCase`) uygun olmalıdır.

## QUAL-004: Error Handling & Validation
- Girdi parametreleri metodun başında guard clause ile doğrulanmalıdır (`null`, boş string, geçersiz aralık).
- Beklenen hatalar uygun HTTP durum kodlarıyla (400, 404, 403) dönülmeli, ham istisnalar yutulmamalıdır.
