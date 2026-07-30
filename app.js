/**
 * Telegram Mini App — App Logic & Telegram WebApp SDK Integration
 */

const tg = window.Telegram?.WebApp;

// Initial Mock / Popular Catalog Items
const POPULAR_BOOKS = [
  {
    title: "Atomic Habits: An Easy & Proven Way",
    author: "James Clear",
    size: "2.4 MB",
    extension: "pdf",
    language: "English",
    ads_url: "https://libgen.li/ads.php?md5=f06197c5060a3c3d8fef4a2f789a2a85",
    category: "psychology"
  },
  {
    title: "Clean Code: A Handbook of Agile Software Craftsmanship",
    author: "Robert C. Martin",
    size: "4.1 MB",
    extension: "pdf",
    language: "English",
    ads_url: "https://libgen.li/ads.php?md5=cd00a16e3e468af8f745c214ad3f0958",
    category: "python"
  },
  {
    title: "Python Crash Course: A Hands-On Project-Based Intro",
    author: "Eric Matthes",
    size: "6.8 MB",
    extension: "pdf",
    language: "English",
    ads_url: "https://libgen.li/ads.php?md5=6992711acf4988f5a2f108d97cef7f04",
    category: "python"
  },
  {
    title: "Rich Dad Poor Dad: What the Rich Teach Their Kids",
    author: "Robert T. Kiyosaki",
    size: "1.8 MB",
    extension: "pdf",
    language: "English",
    ads_url: "https://libgen.li/ads.php?md5=65e5bdb6807bb180ed3af728f3327226",
    category: "business"
  },
  {
    title: "Thinking, Fast and Slow",
    author: "Daniel Kahneman",
    size: "3.2 MB",
    extension: "pdf",
    language: "English",
    ads_url: "https://libgen.li/ads.php?md5=7a4530517ef3b3dcbdfa24216600bba1",
    category: "psychology"
  },
  {
    title: "Deep Learning with Python",
    author: "François Chollet",
    size: "9.5 MB",
    extension: "pdf",
    language: "English",
    ads_url: "https://libgen.li/ads.php?md5=116349309",
    category: "python"
  }
];

let selectedBook = null;
let activeCategory = "trending";
let searchTimer = null;

// Initialize Telegram WebApp
document.addEventListener("DOMContentLoaded", () => {
  if (tg) {
    tg.ready();
    tg.expand();
    
    // Set user greeting from Telegram data
    const user = tg.initDataUnsafe?.user;
    if (user?.first_name) {
      document.getElementById("userName").textContent = `Hello, ${user.first_name} 👋`;
    }
  }

  setupEventListeners();
  renderBooks(POPULAR_BOOKS);
});

function setupEventListeners() {
  // Search Input Debouncing
  const searchInput = document.getElementById("searchInput");
  const clearBtn = document.getElementById("clearBtn");

  searchInput.addEventListener("input", (e) => {
    const val = e.target.value.trim();
    clearBtn.style.display = val ? "block" : "none";

    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      filterBooks(val, activeCategory);
    }, 200);
  });

  clearBtn.addEventListener("click", () => {
    searchInput.value = "";
    clearBtn.style.display = "none";
    filterBooks("", activeCategory);
  });

  // Category Chips Selection
  const chipContainer = document.getElementById("categoryChips");
  chipContainer.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;

    document.querySelectorAll(".chip").forEach(c => c.classList.remove("active"));
    chip.classList.add("active");

    activeCategory = chip.dataset.category;
    const query = searchInput.value.trim();
    filterBooks(query, activeCategory);
  });

  // Modal Close Handlers
  document.getElementById("modalClose").addEventListener("click", closeModal);
  document.getElementById("bookModal").addEventListener("click", (e) => {
    if (e.target.id === "bookModal") closeModal();
  });

  // Deliver Button Handler
  document.getElementById("deliverBtn").addEventListener("click", () => {
    if (!selectedBook) return;

    if (tg) {
      tg.HapticFeedback?.notificationOccurred("success");
      // Send selected book payload back to Telegram Bot via WebApp.sendData
      tg.sendData(JSON.stringify({
        ads_url: selectedBook.ads_url,
        title: selectedBook.title,
        author: selectedBook.author,
        extension: selectedBook.extension
      }));
      tg.close();
    } else {
      alert(`Delivering "${selectedBook.title}" to Telegram Chat!`);
      closeModal();
    }
  });
}

function filterBooks(query, category) {
  let filtered = POPULAR_BOOKS;

  if (category && category !== "trending") {
    filtered = filtered.filter(b => b.category === category);
  }

  if (query) {
    const q = query.toLowerCase();
    filtered = filtered.filter(b => 
      b.title.toLowerCase().includes(q) || 
      b.author.toLowerCase().includes(q)
    );
  }

  renderBooks(filtered);
}

function renderBooks(books) {
  const grid = document.getElementById("booksGrid");
  const skeleton = document.getElementById("skeletonLoader");
  const emptyState = document.getElementById("emptyState");
  const resultCount = document.getElementById("resultCount");

  skeleton.style.display = "none";
  resultCount.textContent = `${books.length} book${books.length !== 1 ? 's' : ''}`;

  if (books.length === 0) {
    grid.style.display = "none";
    emptyState.style.display = "block";
    return;
  }

  emptyState.style.display = "none";
  grid.style.display = "grid";
  grid.innerHTML = "";

  books.forEach(book => {
    const card = document.createElement("div");
    card.className = "book-card";

    // Dynamic cover background
    card.innerHTML = `
      <div class="card-cover">
        <span>📖</span>
        <span class="pdf-tag">PDF</span>
      </div>
      <div>
        <div class="book-title">${escapeHtml(book.title)}</div>
        <div class="book-author">${escapeHtml(book.author)}</div>
      </div>
      <div class="card-footer">
        <span class="book-size">${book.size}</span>
        <button class="btn-get">Get PDF</button>
      </div>
    `;

    card.addEventListener("click", () => openModal(book));
    grid.appendChild(card);
  });
}

function openModal(book) {
  selectedBook = book;
  document.getElementById("modalTitle").textContent = book.title;
  document.getElementById("modalAuthor").textContent = book.author;
  document.getElementById("modalSize").textContent = book.size;
  document.getElementById("modalFormat").textContent = book.extension.toUpperCase();
  document.getElementById("modalLang").textContent = book.language || "English";

  const modal = document.getElementById("bookModal");
  modal.classList.add("open");

  if (tg?.HapticFeedback) {
    tg.HapticFeedback.impactOccurred("light");
  }
}

function closeModal() {
  document.getElementById("bookModal").classList.remove("open");
  selectedBook = null;
}

function escapeHtml(str) {
  return str.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
