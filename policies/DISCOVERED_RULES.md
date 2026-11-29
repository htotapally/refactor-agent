## 📚 Reference Sheet – Refactoring **LegacyOrderReportService**  

### 1️⃣ Architectural & Package‑Boundary Rules  

| Rule ID | Scope | Constraint | Rationale (as in tests) |
|--------|-------|------------|------------------------|
| **JAVA‑DI‑001** | **All classes** | **No field injection** – `@Autowired` / `@Value` on fields is forbidden. Use **constructor injection** only. | Enables easy mocking & clear dependency graph. |
| **JAVA‑DI‑001** (service‑specific) | `@Service` classes | Must **declare at least one constructor parameter** (no zero‑arg constructors). | Guarantees collaborators are supplied via constructor. |
| **JAVA‑DB‑002** | `@Service` classes | **Must not depend on** any `java.sql.*`, `javax.sql.*` or `org.springframework.jdbc.*` types. | Persistence logic belongs in a dedicated `@Repository`. |
| **JAVA‑DB‑002** | `@Repository` classes | Simple class name **must end with `Repository`**. | Enforces a clear persistence layer naming convention. |
| **JAVA‑RES‑003** | **All classes** | **No access to `System.out`, `System.err` or `e.printStackTrace()`**. Use **SLF4J** (`Logger`) instead. | Centralised, configurable logging. |
| **PMD‑DESIGN‑001** | All source files (`src/main/java`) | Cyclomatic complexity must stay below the default PMD threshold. | Keeps methods easy to understand. |
| **PMD‑ERROR‑001** | All source files | **Empty catch blocks** are prohibited. | Guarantees proper error handling. |
| **PMD‑BEST‑001** | All source files | **Unused private methods** are flagged. | Removes dead code. |

> **Package layout that satisfies the above**  

```
com.example.demo
 ├─ domain      (pure POJOs / records)
 ├─ repository  (JDBC / Spring Data collaborators, @Repository)
 ├─ service     (business logic, @Service, no JDBC)
 ├─ facade      (API‑oriented façade, @Component / @RestController)
 └─ legacy      (to be removed)
```

---

### 2️⃣ Canonical Imports  

> **Formatting rule** – each line must be exactly one of the two forms below:  

* **Class import** – `SimpleName`: `import full.package.SimpleName;`  
* **Static‑method import** – `staticMethod(`: `import static full.package.Class.staticMethod;`  

#### 2.1 Domain (`com.example.demo.domain`)  

| SimpleName | Import line |
|------------|-------------|
| `OrderSummary` | `OrderSummary`: `import com.example.demo.domain.OrderSummary;` |

#### 2.2 Repository (`com.example.demo.repository`)  

| SimpleName / staticMethod( | Import line |
|---------------------------|-------------|
| `OrderRepository` | `OrderRepository`: `import com.example.demo.repository.OrderRepository;` |
| `JdbcOrderRepository` | `JdbcOrderRepository`: `import com.example.demo.repository.JdbcOrderRepository;` |
| `Repository` | `Repository`: `import org.springframework.stereotype.Repository;` |
| `DataSource` | `DataSource`: `import javax.sql.DataSource;` |
| `Connection` | `Connection`: `import java.sql.Connection;` |
| `PreparedStatement` | `PreparedStatement`: `import java.sql.PreparedStatement;` |
| `ResultSet` | `ResultSet`: `import java.sql.ResultSet;` |
| `SQLException` | `SQLException`: `import java.sql.SQLException;` |
| `Logger` | `Logger`: `import org.slf4j.Logger;` |
| `LoggerFactory` | `LoggerFactory`: `import org.slf4j.LoggerFactory;` |
| `List` | `List`: `import java.util.List;` |
| `ArrayList` | `ArrayList`: `import java.util.ArrayList;` |
| `Objects` (optional for null‑checks) | `Objects`: `import java.util.Objects;` |

#### 2.3 Service (`com.example.demo.service`)  

| SimpleName / staticMethod( | Import line |
|---------------------------|-------------|
| `OrderReportService` | `OrderReportService`: `import com.example.demo.service.OrderReportService;` |
| `Service` | `Service`: `import org.springframework.stereotype.Service;` |
| `OrderRepository` | `OrderRepository`: `import com.example.demo.repository.OrderRepository;` |
| `OrderSummary` | `OrderSummary`: `import com.example.demo.domain.OrderSummary;` |
| `Logger` | `Logger`: `import org.slf4j.Logger;` |
| `LoggerFactory` | `LoggerFactory`: `import org.slf4j.LoggerFactory;` |
| `List` | `List`: `import java.util.List;` |
| `DataAccessException` (custom unchecked) | `DataAccessException`: `import com.example.demo.exception.DataAccessException;` |

#### 2.4 Facade (`com.example.demo.facade`)  

| SimpleName / staticMethod( | Import line |
|---------------------------|-------------|
| `OrderReportFacade` | `OrderReportFacade`: `import com.example.demo.facade.OrderReportFacade;` |
| `Component` | `Component`: `import org.springframework.stereotype.Component;` |
| `OrderReportService` | `OrderReportService`: `import com.example.demo.service.OrderReportService;` |
| `OrderSummary` | `OrderSummary`: `import com.example.demo.domain.OrderSummary;` |
| `List` | `List`: `import java.util.List;` |
| `Logger` | `Logger`: `import org.slf4j.Logger;` |
| `LoggerFactory` | `LoggerFactory`: `import org.slf4j.LoggerFactory;` |

#### 2.5 Tests (JUnit 5 + Mockito)  

| SimpleName / staticMethod( | Import line |
|---------------------------|-------------|
| `Test` | `Test`: `import org.junit.jupiter.api.Test;` |
| `ExtendWith` | `ExtendWith`: `import org.junit.jupiter.api.extension.ExtendWith;` |
| `MockitoExtension` | `MockitoExtension`: `import org.mockito.junit.jupiter.MockitoExtension;` |
| `Mock` | `Mock`: `import org.mockito.Mock;` |
| `InjectMocks` | `InjectMocks`: `import org.mockito.InjectMocks;` |
| `when` | `when(`: `import static org.mockito.Mockito.when;` |
| `verify` | `verify(`: `import static org.mockito.Mockito.verify;` |
| `anyString` | `anyString(`: `import static org.mockito.ArgumentMatchers.anyString;` |
| `assertEquals` | `assertEquals(`: `import static org.junit.jupiter.api.Assertions.assertEquals;` |
| `assertTrue` | `assertTrue(`: `import static org.junit.jupiter.api.Assertions.assertTrue;` |
| `assertThrows` | `assertThrows(`: `import static org.junit.jupiter.api.Assertions.assertThrows;` |

---

### 3️⃣ Required Annotations, Constructor‑Injection & Exception‑Handling Patterns  

| Concern | What to Use | Code Sketch (minimal) |
|---------|-------------|-----------------------|
| **Domain objects** | Plain Java **record** or immutable class – **no Spring annotations**. | ```java public record OrderSummary(long id, String customerName, double totalAmount) {} ``` |
| **Repository** | `@Repository` on concrete class. <br> **Inject** a `DataSource` (or `JdbcTemplate`) via **constructor**. <br> Use **SLF4J** for logging. <br> **Never** expose `ResultSet` outside the repository. | ```java @Repository class JdbcOrderRepository implements OrderRepository { private final DataSource ds; private static final Logger LOG = LoggerFactory.getLogger(JdbcOrderRepository.class); public JdbcOrderRepository(DataSource ds) { this.ds = Objects.requireNonNull(ds); } @Override public List<OrderSummary> findByRegion(String region) { try (Connection c = ds.getConnection(); PreparedStatement ps = c.prepareStatement( SQL )) { ps.setString(1, region); try (ResultSet rs = ps.executeQuery()) { List<OrderSummary> list = new ArrayList<>(); while (rs.next()) { list.add(new OrderSummary(rs.getLong("id"), rs.getString("customer_name"), rs.getDouble("total_amount"))); } return list; } } catch (SQLException ex) { LOG.error("Failed to query orders for region {}: {}", region, ex.getMessage(), ex); throw new DataAccessException("DB error", ex); } } } ``` |
| **Service** | `@Service` on the business‑logic class. <br> **Constructor‑inject** the `OrderRepository`. <br> **Do not** import any `java.sql.*` packages. <br> Log at **INFO/DEBUG** level; wrap repository exceptions in a **service‑level unchecked exception** if you need to add context. | ```java @Service class OrderReportService { private final OrderRepository repo; private static final Logger LOG = LoggerFactory.getLogger(OrderReportService.class); public OrderReportService(OrderRepository repo) { this.repo = Objects.requireNonNull(repo); } public List<OrderSummary> getOrdersByRegion(String region) { LOG.debug("Fetching orders for region {}", region); try { return repo.findByRegion(region); } catch (DataAccessException dae) { LOG.warn("Unable to retrieve orders for region {}", region, dae); throw dae; } } } ``` |
| **Facade / API layer** | `@Component` (or `@RestController` if exposing HTTP). <br> **Constructor‑inject** the `OrderReportService`. <br> Translate service‑level exceptions to appropriate **HTTP** (or higher‑level) responses. | ```java @Component class OrderReportFacade { private final OrderReportService service; private static final Logger LOG = LoggerFactory.getLogger(OrderReportFacade.class); public OrderReportFacade(OrderReportService service) { this.service = Objects.requireNonNull(service); } public List<OrderSummary> fetch(String region) { LOG.info("Facade request for region {}", region); return service.getOrdersByRegion(region); } } ``` |
| **Exception hygiene** | Create a **runtime** exception hierarchy under `com.example.demo.exception`. <br> Example: `DataAccessException extends RuntimeException`. <br> **Never** swallow exceptions; always log and re‑throw (or translate). | ```java package com.example.demo.exception; public class DataAccessException extends RuntimeException { public DataAccessException(String msg, Throwable cause) { super(msg, cause); } } ``` |
| **Logging** | Use **SLF4J** (`Logger` + `LoggerFactory`). <br> No `System.out.println`, `e.printStackTrace()`, or `System.err`. | ```java private static final Logger LOG = LoggerFactory.getLogger(MyClass.class); LOG.error("msg {}", var, ex); ``` |
| **Testing (Mockito)** | Annotate test class with `@ExtendWith(MockitoExtension.class)`. <br>
- **Enforce Mockito Extension**: All JUnit 5 test classes that use Mockito (e.g., contain `@Mock`, `@InjectMocks`, or `Mockito.*` calls) must be annotated with `@ExtendWith(MockitoExtension.class)` and import the corresponding extension to ensure proper initialization.
