import os, re, json, time, html as H
import urllib.parse
import io
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from urllib.parse import urlparse, urljoin, parse_qs
import requests
import trafilatura
from bs4 import BeautifulSoup
import openai
import openroles
import asyncio
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

BASE = os.path.dirname(os.path.abspath(__file__))
SEEN_FILE = os.path.join(BASE, "seen.json")

MAX_PER_RUN = int(os.getenv("MAX_PER_RUN", "3"))
CATEGORY_ID = int(os.getenv("CATEGORY_ID", "0") or 0)
UA = "Mozilla/5.0 (compatible; icorpusjobsbot/1.0)"

WHATSAPP = "https://whatsapp.com/channel/0029VbEEkA135fLo9hZ1eg0z"
TELEGRAM = "https://t.me/ncradarsh"

# --- WORDPRESS SETUP ---
WP_URL = "https://icorpture.com/wp-json/wp/v2/posts"
WP_MEDIA = "https://icorpture.com/wp-json/wp/v2/media"
WP_AUTH = (os.environ["WP_USER"], os.environ["WP_APP_PASSWORD"])

# --- GEMINI SETUP ---
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

if not GEMINI_KEY:
    raise Exception("GEMINI_API_KEY missing!")

gemini_client = openai.OpenAI(
    api_key=GEMINI_KEY,
    base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
)

PROMPT = """You extract private job details from the US job description.
Return ONLY a JSON object with these keys:
{
 "summary": "3-4 simple English sentences summarizing the job role",
 "meta_description": "150-160 character summary in simple English for Google search snippet (include job title, company, location)",
 "meta_keywords": ["keyword1", "keyword2", "keyword3", "keyword4", "keyword5"],
 "salary_details": ["Salary: $XX,XXX - $XX,XXX per year", "Job Type: Full-time/Part-time"],
 "eligibility": ["Degree/Experience required", "Skills required"],
 "application_process": ["How to apply", "Required documents"],
 "important_dates": ["Posted Date: ...", "Application Deadline if any"],
 "location": "City, State or Remote",
 "category": "us_it | us_healthcare | us_finance | us_sales | us_remote | us_other"
}
Rules:
- Never invent facts, dates, or numbers. Use exact data from source.
- Filter out "100% commission" or "1099 independent contractor" jobs (return empty summary for them).
- For "meta_description", keep it 150-160 characters and do not mention any other website name.
- For "meta_keywords", generate 5-8 relevant search keywords.
- Keep it concise and professional.

Source:
"""

# ---------------- helpers ----------------
def load_seen():
    if os.path.exists(SEEN_FILE):
        try:
            with open(SEEN_FILE, encoding="utf-8") as f: 
                return set(json.load(f))
        except: 
            return set()
    return set()

def save_seen(seen):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(seen), f, ensure_ascii=False, indent=0)

def fetch_jobicy_jobs():
    url = "https://jobicy.com/api/jobs"
    params = {"count": 50, "geo": "usa"}
    try:
        r = requests.get(url, params=params, timeout=30)
        r.raise_for_status()
        data = r.json()
        jobs = data.get("jobs", [])
        all_jobs = []
        for job in jobs:
            all_jobs.append({
                "title": job.get("jobTitle", ""),
                "url": job.get("url", ""),
                "description": job.get("jobDescription", "") or job.get("jobExcerpt", ""),
                "location": job.get("jobGeo", "USA"),
                "company": job.get("companyName", "Unknown"),
            })
        return all_jobs
    except Exception as e:
        print("Jobicy fetch error:", e)
        return []

def fetch_remoteok_jobs():
    try:
        r = requests.get("https://remoteok.com/api", timeout=30)
        r.raise_for_status()
        jobs = r.json()
        all_jobs = []
        for job in jobs[1:]:
            all_jobs.append({
                "title": job.get("position", ""),
                "url": job.get("url", ""),
                "description": job.get("description", ""),
                "location": job.get("location", "Remote"),
                "company": job.get("company", "Unknown"),
            })
        return all_jobs
    except Exception as e:
        print("RemoteOK fetch error:", e)
        return []

async def _fetch_dice_async(keyword="software engineer", results=50):
    async with streamable_http_client("https://mcp.dice.com/mcp") as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "search_jobs",
                arguments={
                    "keyword": keyword,
                    "workplace_types": ["Remote"],
                    "posted_date": "SEVEN",
                    "jobs_per_page": results
                }
            )
            return result

def fetch_dice_jobs(keyword="software engineer"):
    try:
        result = asyncio.run(_fetch_dice_async(keyword))
        
        jobs_data = []
        if hasattr(result, "structuredContent") and result.structuredContent:
            jobs_data = result.structuredContent.get("jobs", result.structuredContent)
        elif hasattr(result, "content") and result.content:
            for item in result.content:
                if hasattr(item, "text"):
                    try:
                        parsed = json.loads(item.text)
                        jobs_data = parsed.get("jobs", parsed) if isinstance(parsed, dict) else parsed
                    except:
                        pass
        
        all_jobs = []
        for job in jobs_data if isinstance(jobs_data, list) else []:
            all_jobs.append({
                "title": job.get("title", ""),
                "url": job.get("detailsPageUrl", ""),
                "description": job.get("description", "") or job.get("summary", ""),
                "location": job.get("jobLocation", "Remote"),
                "company": job.get("companyName", "Unknown"),
            })
        print(f"Dice fetched {len(all_jobs)} jobs")
        return all_jobs
    except Exception as e:
        print("Dice fetch error:", e)
        return []

def fetch_us_jobs():
    boards = ["greenhouse:figma", "lever:zoox", "ashby:linear"]
    all_jobs = []
    for board in boards:
        try:
            jobs = openroles.fetch(board, limit=10)
            for job in jobs:
                if isinstance(job, dict):
                    all_jobs.append({
                        "title": job.get("title", ""),
                        "url": job.get("url", ""),
                        "description": job.get("description", "") or "",
                        "location": job.get("location", "") or "",
                        "company": job.get("company", board.split(":")[-1].title()),
                    })
                elif hasattr(job, "title"):
                    all_jobs.append({
                        "title": getattr(job, "title", ""),
                        "url": getattr(job, "url", ""),
                        "description": getattr(job, "description", "") or "",
                        "location": getattr(job, "location", "") or "",
                        "company": getattr(job, "board", board.split(":")[-1].title()),
                    })
        except Exception as e:
            print(f"Board {board} fetch error:", e)
    return all_jobs

def parse_json(out):
    if not out or not isinstance(out, str):
        return None
    out = out.strip()
    out = re.sub(r"^```(?:json)?|```$", "", out, flags=re.M).strip()
    try:
        return json.loads(out)
    except Exception:
        return None

def extract_json(text):
    msg = [{"role": "user", "content": PROMPT + text[:8000]}]
    try:
        r = gemini_client.chat.completions.create(model=GEMINI_MODEL, messages=msg)
        return parse_json(r.choices[0].message.content)
    except Exception as e:
        print("Gemini API Error:", e)
        return None

# ---------------- HTML Design ----------------
def e(x): return H.escape(str(x or ""))

def bar(text, color):
    return f'<div style="background:{color};color:#fff;text-align:center;font-weight:700;padding:9px 8px;font-size:18px;">{e(text)}</div>'

def ul(items):
    items = [i for i in (items or []) if str(i).strip()]
    if not items: return ""
    lis = "".join(f'<li style="margin:6px 0">{e(i)}</li>' for i in items)
    return f'<ul style="margin:0;padding:10px 12px 10px 30px;font-size:15px;line-height:1.5;">{lis}</ul>'

def box(title, color, items):
    content = ul(items)
    if not content: return ""
    return f'<div style="border:1px solid #ccc;border-radius:4px;overflow:hidden;margin-bottom:14px;">{bar(title, color)}{content}</div>'

def render(d, job_url):
    P, DARK = "#1EA0C3", "#40464D"
    out = ['<div style="font-size:17px;line-height:1.6;font-family:sans-serif;max-width:100%;">']
    
    if d.get("summary"):
        out.append(f'<div style="border:1px solid #ccc;margin-bottom:14px;border-radius:4px;overflow:hidden;">{bar("Job Overview", P)}<p style="padding:10px 14px;margin:0;font-size:16px;">{e(d.get("summary"))}</p></div>')
    
    if d.get("location"):
        out.append(f'<p style="font-weight:700;margin-bottom:10px;">Location: {e(d.get("location"))}</p>')

    out.append(box("Salary & Job Type", "#6610F2", d.get("salary_details")))
    out.append(box("Eligibility & Requirements", "#188038", d.get("eligibility")))
    out.append(box("How to Apply", DARK, d.get("application_process")))
    out.append(box("Important Dates", "#D63384", d.get("important_dates")))

    if job_url:
        out.append(f'<div style="text-align:center;margin:20px 0;"><a href="{e(job_url)}" target="_blank" rel="noopener nofollow" style="background:#E8590C;color:#fff;padding:12px 24px;border-radius:6px;font-weight:700;text-decoration:none;font-size:16px;">Apply Now / View Original Job</a></div>')

    out.append(f'<div style="padding:15px 0;text-align:center;clear:both;"><a href="{WHATSAPP}" target="_blank" style="display:inline-block;background:#25D366;color:#fff;padding:10px 18px;margin:5px;border-radius:6px;text-decoration:none;font-weight:700;">WhatsApp Channel</a><a href="{TELEGRAM}" target="_blank" style="display:inline-block;background:#229ED9;color:#fff;padding:10px 18px;margin:5px;border-radius:6px;text-decoration:none;font-weight:700;">Telegram Channel</a></div>')
    out.append('</div>')
    return "".join(out)

# ---------------- WordPress Image Generator ----------------
def generate_text_image(title, location="", company=""):
    try:
        WIDTH, HEIGHT = 1344, 756
        
        prompt = "American flag and corporate building background, professional, clean, modern gradient blue and red, no text, high quality 4k"
        bg_url = f"https://image.pollinations.ai/prompt/{urllib.parse.quote(prompt)}?width={WIDTH}&height={HEIGHT}&nologo=true"
        
        response = requests.get(bg_url, timeout=30)
        if response.status_code != 200:
            print("Background image fetch failed")
            return None
            
        bg_img = Image.open(io.BytesIO(response.content)).convert("RGBA")
        bg_img = bg_img.resize((WIDTH, HEIGHT)).filter(ImageFilter.GaussianBlur(radius=1)) 
        
        overlay = Image.new('RGBA', bg_img.size, (0, 0, 20, 150)) 
        bg_img = Image.alpha_composite(bg_img, overlay)
        draw = ImageDraw.Draw(bg_img)
        
        try:
            font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
            title_font = ImageFont.truetype(font_path, 75) 
            info_font = ImageFont.truetype(font_path, 45)
            tag_font = ImageFont.truetype(font_path, 35)
        except:
            title_font = ImageFont.load_default()
            info_font = ImageFont.load_default()
            tag_font = ImageFont.load_default()

        def draw_centered_text(text, y, font, color="white", shadow=True):
            if not text: return
            bbox = draw.textbbox((0, 0), text, font=font)
            w = bbox[2] - bbox[0]
            x = (WIDTH - w) / 2
            if shadow:
                draw.text((x+3, y+3), text, font=font, fill=(0, 0, 0, 200))
            draw.text((x, y), text, font=font, fill=color)

        draw_centered_text("US PRIVATE JOB", 60, tag_font, color="#FF5733")

        words = title.upper().split()
        lines, cur = [], ""
        for w in words:
            bbox = draw.textbbox((0, 0), cur + " " + w, font=title_font)
            if (bbox[2] - bbox[0]) < (WIDTH - 100):
                cur += " " + w if cur else w
            else:
                lines.append(cur)
                cur = w
        if cur: lines.append(cur)

        y_title = 180 if len(lines) >= 3 else 220
        for i, line in enumerate(lines):
            draw_centered_text(line.strip(), y_title + i*90, title_font, color="#FFD700")
            
        y_end = y_title + len(lines)*90 + 40

        if company:
            draw_centered_text(f"Company: {company}", y_end, info_font, color="#FFFFFF")
            y_end += 70
            
        if location:
            draw_centered_text(f"Location: {location}", y_end, info_font, color="#4FC3F7")

        btn_text = "APPLY NOW"
        bbox = draw.textbbox((0, 0), btn_text, font=info_font)
        bw, bh = bbox[2] - bbox[0] + 80, bbox[3] - bbox[1] + 40
        bx = (WIDTH - bw) / 2
        by = HEIGHT - 140
        draw.rectangle([bx, by, bx+bw, by+bh], fill="#E8590C", outline="white", width=3)
        draw_centered_text(btn_text, by + 15, info_font, color="white")

        output = io.BytesIO()
        bg_img.convert("RGB").save(output, format="JPEG", quality=95)
        output.seek(0)
        return output.getvalue()
    except Exception as ex:
        print("Text Image generation error:", ex)
        return None

# ---------------- WordPress Upload ----------------
def upload_image(image_data):
    try:
        if not isinstance(image_data, bytes): return None
        m = requests.post(
            WP_MEDIA, auth=WP_AUTH, 
            headers={"Content-Disposition": 'attachment; filename="usjob.jpg"', "Content-Type": "image/jpeg"}, 
            data=image_data, timeout=30
        )
        if m.ok: return m.json()["id"]
        else: print("WP Media upload failed:", m.text)
    except Exception as ex: print("Image upload error:", ex)
    return None

def post_draft(title, content, mid=None, category_key="us_other", company="", job_location="", salary_range="", meta_desc="", meta_keywords=""):
    CATEGORY_MAP = {
        "us_it": int(os.getenv("CAT_US_IT", CATEGORY_ID)),
        "us_healthcare": int(os.getenv("CAT_US_HEALTHCARE", CATEGORY_ID)),
        "us_finance": int(os.getenv("CAT_US_FINANCE", CATEGORY_ID)),
        "us_sales": int(os.getenv("CAT_US_SALES", CATEGORY_ID)),
        "us_remote": int(os.getenv("CAT_US_REMOTE", CATEGORY_ID)),
        "us_other": CATEGORY_ID
    }
    cat_id = CATEGORY_MAP.get(category_key, CATEGORY_ID)

    data = {"title": title, "content": content, "status": "draft"}
    if cat_id: data["categories"] = [cat_id]
    if mid: data["featured_media"] = mid

    data["meta"] = {
        "company_name": company,
        "job_location": job_location,
        "salary_range": salary_range,
        "meta_description": meta_desc,
        "meta_keywords": meta_keywords
    }

    r = requests.post(WP_URL, auth=WP_AUTH, json=data, timeout=60)
    r.raise_for_status()
    return r.json()["link"]

# ---------------- Main ----------------
def main():
    seen = load_seen()
    done = 0
    
    # Jobicy + RemoteOK + Dice (aur chahein toh fetch_us_jobs bhi add karein)
    jobs = fetch_jobicy_jobs() + fetch_remoteok_jobs() + fetch_dice_jobs()
    print(f"Fetched {len(jobs)} jobs from boards.")
    
    for job in jobs:
        if done >= MAX_PER_RUN: break
        
        if not isinstance(job, dict): continue
        
        job_url = job.get("url", "")
        title = job.get("title", "US Job")
        desc = job.get("description", "")
        company = job.get("company", "Unknown Company")
        
        if not job_url or job_url in seen: continue
        
        try:
            data = extract_json(f"Title: {title}\nCompany: {company}\nDescription: {desc}")
            
            if not isinstance(data, dict) or not data.get("summary"):
                print("Skipped invalid/commission job:", title)
                seen.add(job_url)
                continue
                
        except Exception as ex:
            print("JSON error:", ex)
            continue

        content = render(data, job_url)
        cat_key = data.get("category", "us_other")
        
        try:
            img_bytes = generate_text_image(title, data.get("location", ""), company)
            mid = upload_image(img_bytes) if img_bytes else None
            
            time.sleep(10)

            salary_str = " ".join(data.get("salary_details", []))
            meta_desc = data.get("meta_description", "")
            meta_kw = data.get("meta_keywords", [])
            if isinstance(meta_kw, list):
                meta_kw = ", ".join(meta_kw)

            link = post_draft(
                title,
                content,
                mid=mid,
                category_key=cat_key,
                company=company,
                job_location=data.get("location", ""),
                salary_range=salary_str,
                meta_desc=meta_desc,
                meta_keywords=meta_kw
            )
            
            print("Draft created:", link)
            seen.add(job_url)
            save_seen(seen)
            done += 1
            time.sleep(5)
        except Exception as ex:
            print("WP error:", ex)
            
    save_seen(seen)
    print("Done. Total drafts:", done)

if __name__ == "__main__":
    main()
