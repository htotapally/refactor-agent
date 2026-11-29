# Canonical Java & Test Imports

## Standard Type Imports
- `List`: `import java.util.List;`
- `Map`: `import java.util.Map;`
- `Set`: `import java.util.Set;`
- `ArrayList`: `import java.util.ArrayList;`
- `HashMap`: `import java.util.HashMap;`
- `Optional`: `import java.util.Optional;`
- `Value`: `import org.springframework.beans.factory.annotation.Value;`
- `Service`: `import org.springframework.stereotype.Service;`
- `Repository`: `import org.springframework.stereotype.Repository;`
- `Test`: `import org.junit.jupiter.api.Test;`
- `BeforeEach`: `import org.junit.jupiter.api.BeforeEach;`
- `ExtendWith`: `import org.junit.jupiter.api.extension.ExtendWith;`
- `Mock`: `import org.mockito.Mock;`
- `InjectMocks`: `import org.mockito.InjectMocks;`
- `MockitoExtension`: `import org.mockito.junit.jupiter.MockitoExtension;`
- `Backoff`: `import org.springframework.retry.annotation.Backoff;`
- `Collections`: `import java.util.Collections;`

## Static Method Imports
- `any(`: `import static org.mockito.ArgumentMatchers.any;`
- `anyString(`: `import static org.mockito.ArgumentMatchers.anyString;`
- `when(`: `import static org.mockito.Mockito.when;`
- `doThrow(`: `import static org.mockito.Mockito.doThrow;`
- `verify(`: `import static org.mockito.Mockito.verify;`
- `assertEquals(`: `import static org.junit.jupiter.api.Assertions.assertEquals;`
- `assertThrows(`: `import static org.junit.jupiter.api.Assertions.assertThrows;`
- `assertNotNull(`: `import static org.junit.jupiter.api.Assertions.assertNotNull;`
- `DataAccessException`: `import org.springframework.dao.DataAccessException;`
- `TransientDataAccessException`: `import org.springframework.dao.TransientDataAccessException;`
- `DataRetrievalFailureException`: `import org.springframework.dao.DataRetrievalFailureException;`
- `QueryTimeoutException`: `import org.springframework.dao.QueryTimeoutException;`
- `Retryable`: `import org.springframework.retry.annotation.Retryable;`
