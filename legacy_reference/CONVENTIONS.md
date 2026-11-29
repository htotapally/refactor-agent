# Project Architecture & Testing Conventions

## Java & Spring Boot Standards
- Target Java 21 and Spring Boot 3.5.
- Use constructor injection (`private final` fields, single constructor) on all `@Service` and `@Repository` beans; never use field `@Autowired` or `@Value` inside service classes.
- Never import `java.sql.*` inside `@Service` or domain packages; isolate database access inside `@Repository` adapters using `NamedParameterJdbcTemplate`.
- Use Java `record` types for immutable DTOs.
- Repository interfaces MUST be plain Java interfaces (do NOT extend JpaRepository or CrudRepository; Spring Data JPA is not used in this project).
- Never import `java.sql.*` or declare `throws SQLException` inside `@Service`, repository interfaces, or domain packages; isolate JDBC and `SQLException` handling inside `@Repository` adapters using `NamedParameterJdbcTemplate`.
- Custom domain `RuntimeException` classes MUST define both `(String message)` and `(String message, Throwable cause)` constructors.
- Custom domain `RuntimeException` classes MUST define BOTH constructors: `public CustomException(String message)` and `public CustomException(String message, Throwable cause)`.
- ONLY reference existing domain DTO/exception types present in Context files (e.g., `OrderSummary`); never invent non-existent domain classes like `Order`.

## Resilience & Exception Translation
- Annotate transient-sensitive service methods with `@Retryable(retryFor = TransientDataAccessException.class, maxAttempts = 3, backoff = @Backoff(delay = 200))`.
- Rethrow `TransientDataAccessException` directly so Spring Retry can intercept it; catch non-transient `DataAccessException` and wrap it in a domain `RuntimeException`.

## Unit Testing (JUnit 5 + Mockito)
- Write fast, isolated unit tests annotated with `@ExtendWith(MockitoExtension.class)`, `@Mock`, and `@InjectMocks`.
- Never use `@SpringBootTest`, `@MockBean`, or `@Autowired` in unit tests.
- Because Spring AOP proxies (`@Retryable`) are inactive in pure Mockito unit tests, do NOT test multi-attempt retry counts on mocked repositories; stub `when(repo.method(...)).thenThrow(new QueryTimeoutException("timeout"))` and verify propagation with `assertThrows(QueryTimeoutException.class, () -> service.method(...))`.
- To test non-transient persistence failure translation, stub `when(repo.method(...)).thenThrow(new DataRetrievalFailureException("failure"))` and capture `PersistenceException ex = assertThrows(PersistenceException.class, () -> service.method(...));` before asserting on `ex.getMessage()`.
- NEVER call `MockitoAnnotations.openMocks(this)` or write a `@BeforeEach` setup method when using `@ExtendWith(MockitoExtension.class)` with `@Mock` and `@InjectMocks` (calling `openMocks(this)` replaces the `@Mock` field with a new mock instance that is NOT injected into `@InjectMocks`).
- In unit tests, ALWAYS annotate `@Mock` on the **interface type** injected into the `@Service` constructor (e.g., `@Mock private OrderRepository orderRepository;`), NEVER on the concrete JDBC implementation class (`JdbcOrderRepository`).

## Static Analysis (PMD 7 & ArchUnit)
- Keep imports explicit and minimal (no unused or wildcard imports).
- Ensure every injected dependency field in `@Service` classes is actively invoked.
- Include meaningful assertion messages or standard JUnit 5 `assertEquals`/`assertThrows` assertions in every `@Test` method.
